"""Tests for ARISE — Self-Evolving Memory (arXiv:2611.23588)."""
import unittest
import tempfile

from omega_core.arise import (
    AriseMemory,
    Lesson,
    MacroGuideline,
    get_default_arise,
    VALID_STATUS,
    VALID_CONFIDENCE,
)
from omega_core import get_paths


class TestLessonMining(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.am = AriseMemory(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_mine_lesson(self):
        r = self.am.mine_lesson(
            text="Snapshot before edit",
            evidence_ref="mission:M-1/step:2",
            origin="TOOL",
            task_family="coding",
        )
        self.assertIsInstance(r, Lesson)
        self.assertEqual(r.status, "candidate")
        self.assertEqual(r.support_at_mine, 1)

    def test_missing_evidence_rejected(self):
        # Fail-closed: no evidence ref = not a lesson
        r = self.am.mine_lesson(text="trust me", evidence_ref="", origin="inferred")
        self.assertEqual(r["rejected"], "missing_evidence_ref")

    def test_unknown_confidence_rejected(self):
        r = self.am.mine_lesson(text="x", evidence_ref="e", origin="TOOL", confidence="vibes")
        self.assertIn("rejected", r)

    def test_re_mining_increments_support(self):
        self.am.mine_lesson(text="Same lesson", evidence_ref="e1", origin="TOOL")
        self.am.mine_lesson(text="Same lesson", evidence_ref="e1", origin="TOOL")
        lessons = self.am.list_lessons()
        self.assertEqual(len(lessons), 1)
        self.assertEqual(lessons[0]["support_at_mine"], 2)

    def test_empty_text_rejected(self):
        with self.assertRaises(ValueError):
            self.am.mine_lesson(text="", evidence_ref="e", origin="TOOL")


class TestConsolidation(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.am = AriseMemory(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_consolidate_creates_macro_with_provenance(self):
        for i in range(3):
            self.am.mine_lesson(text=f"lesson {i}", evidence_ref=f"e{i}", origin="TOOL", task_family="coding")
            self.am.mine_lesson(text=f"lesson {i}", evidence_ref=f"e{i}", origin="TOOL", task_family="coding")  # x2 support
        r = self.am.consolidate(task_family="coding", min_support=2)
        self.assertEqual(r["macros_created"], 1)
        macros = self.am.list_macros(task_family="coding")
        self.assertEqual(len(macros), 1)
        # Provenance must be preserved — every lesson id and evidence ref kept
        self.assertEqual(len(macros[0]["lesson_ids"]), 3)
        self.assertEqual(len(macros[0]["evidence_refs"]), 3)

    def test_no_consolidation_below_min_support(self):
        self.am.mine_lesson(text="once", evidence_ref="e", origin="TOOL", task_family="coding")
        r = self.am.consolidate(task_family="coding", min_support=2)
        self.assertEqual(r["macros_created"], 0)

    def test_family_isolation(self):
        for i in range(3):
            self.am.mine_lesson(text=f"t{i}", evidence_ref=f"e{i}", origin="TOOL", task_family="coding")
            self.am.mine_lesson(text=f"t{i}", evidence_ref=f"e{i}", origin="TOOL", task_family="coding")
        self.am.consolidate(task_family="gaming", min_support=2)
        self.assertEqual(len(self.am.list_macros(task_family="coding")), 0)


class TestBudgetedServing(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.am = AriseMemory(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _seed_macros(self, n):
        for i in range(n):
            for _ in range(2):
                self.am.mine_lesson(text=f"lesson{i}", evidence_ref=f"e{i}", origin="TOOL", task_family="coding")
            self.am.consolidate(task_family="coding", min_support=2, max_lessons_per_macro=3)

    def test_strong_model_gets_full_set(self):
        self._seed_macros(3)
        r = self.am.serve(task_family="coding", model_strength="strong")
        self.assertEqual(r["budget"], "full")
        self.assertEqual(r["dropped_for_budget"], 0)

    def test_weak_model_gets_budgeted_subset(self):
        for i in range(6):
            for _ in range(2):
                self.am.mine_lesson(text=f"lesson{i}", evidence_ref=f"e{i}", origin="TOOL", task_family="coding")
            self.am.consolidate(task_family="coding", min_support=2, max_lessons_per_macro=3)
        r = self.am.serve(task_family="coding", model_strength="weak")
        self.assertEqual(r["budget"], 20)
        # available (6) < budget (20) so nothing dropped, but the budget is recorded
        self.assertEqual(r["served_count"], min(6, 10))


class TestBackfireMonitor(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.am = AriseMemory(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _one_macro(self):
        for _ in range(2):
            self.am.mine_lesson(text="always snapshot", evidence_ref="e", origin="TOOL", task_family="coding")
        self.am.consolidate(task_family="coding", min_support=2)
        return self.am.list_macros(task_family="coding")[0]["macro_id"]

    def test_positive_raises_benefit(self):
        mid = self._one_macro()
        r = self.am.record_outcome(mid, positive=True, benefit_delta=0.5)
        self.assertEqual(r["benefit_score"], 0.5)
        self.assertEqual(r["backfire_count"], 0)

    def test_double_backfire_demotes(self):
        mid = self._one_macro()
        self.am.record_outcome(mid, positive=False, benefit_delta=0.3)
        r = self.am.record_outcome(mid, positive=False, benefit_delta=0.3)
        self.assertEqual(r["status"], "demoted")

    def test_demoted_excluded_from_serving(self):
        mid = self._one_macro()
        self.am.record_outcome(mid, positive=False)
        self.am.record_outcome(mid, positive=False)
        r = self.am.serve(task_family="coding", model_strength="strong")
        served_ids = [m["macro_id"] for m in r["served"]]
        self.assertNotIn(mid, served_ids)

    def test_unknown_macro_rejected(self):
        r = self.am.record_outcome("MCR-nope", positive=True)
        self.assertIn("rejected", r)


class TestStats(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.am = AriseMemory(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_stats(self):
        self.am.mine_lesson(text="x", evidence_ref="e", origin="TOOL")
        st = self.am.stats()
        self.assertEqual(st["lessons"], 1)
        self.assertEqual(st["macros"], 0)


class TestSingleton(unittest.TestCase):
    def test_default_arise(self):
        import omega_core.arise as m
        m._default = None
        a = m.get_default_arise()
        b = m.get_default_arise()
        self.assertIs(a, b)


if __name__ == "__main__":
    unittest.main()