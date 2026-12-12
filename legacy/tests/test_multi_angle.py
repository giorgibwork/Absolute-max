"""Tests for Multi-Angle Ambition Protocol."""
import unittest
import tempfile

from omega_core.multi_angle import (
    MultiAngleEngine,
    Hypothesis,
    AttackPath,
    CrossAngleDiscovery,
    AmbitionLevel,
    ANGLES,
    get_default_engine,
)
from omega_core import get_paths


class TestAngles(unittest.TestCase):
    def test_15_angles(self):
        self.assertEqual(len(ANGLES), 15)
        expected = {
            "first_principles", "scientific", "mathematical", "engineering",
            "adversarial", "contrarian", "systems_thinking", "experimental",
            "historical", "cross_disciplinary", "economic", "operational",
            "alternative_architecture", "future_frontier", "reverse_problem",
        }
        self.assertEqual(set(ANGLES.keys()), expected)


class TestHypothesisGeneration(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.engine = MultiAngleEngine(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_generate_all_angles(self):
        hyps = self.engine.generate_hypotheses("Optimize terminal startup latency")
        self.assertEqual(len(hyps), 15)
        angles = {h.angle for h in hyps}
        self.assertEqual(len(angles), 15)  # all 15 distinct angles

    def test_each_angle_unique_method(self):
        hyps = self.engine.generate_hypotheses("Test objective")
        methods = {h.method for h in hyps}
        self.assertEqual(len(methods), 15)  # all methods different

    def test_hypothesis_confidence_zero(self):
        hyps = self.engine.generate_hypotheses("Test objective")
        for h in hyps:
            self.assertEqual(h.confidence, 0.0)

    def test_hypothesis_persistence(self):
        hyps = self.engine.generate_hypotheses("Persist test")
        self.assertEqual(len(self.engine.hypotheses), 15)
        retrieved = self.engine.hypotheses[hyps[0].hypothesis_id]
        self.assertEqual(retrieved.claim, hyps[0].claim)


class TestAttackPaths(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.engine = MultiAngleEngine(self.paths)
        self.hyps = self.engine.generate_hypotheses("Test attack paths")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_create_attack_path(self):
        hyp = self.hyps[0]
        path = self.engine.create_attack_path(
            hyp.hypothesis_id,
            method="Empirical benchmark",
            tools=["hyperfine", "ruff"],
            sources=["local corpus", "web search"],
        )
        self.assertEqual(path.hypothesis_id, hyp.hypothesis_id)
        self.assertEqual(path.status, "proposed")
        self.assertEqual(path.tools_used, ["hyperfine", "ruff"])

    def test_complete_attack_path(self):
        hyp = self.hyps[0]
        path = self.engine.create_attack_path(hyp.hypothesis_id, method="test")
        completed = self.engine.complete_attack_path(
            path.path_id,
            findings=["Finding A", "Finding B"],
            contradictions=["Contradiction C"],
            unique_discoveries=["Unique D"],
            result={"score": 0.9},
        )
        self.assertEqual(completed.status, "completed")
        self.assertEqual(len(completed.findings), 2)
        self.assertEqual(len(completed.contradictions), 1)
        self.assertEqual(len(completed.unique_discoveries), 1)
        self.assertEqual(completed.result["score"], 0.9)

    def test_unknown_hypothesis_rejected(self):
        with self.assertRaises(ValueError):
            self.engine.create_attack_path("UNKNOWN", method="test")


class TestCrossAngleDiscovery(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.engine = MultiAngleEngine(self.paths)
        self.hyps = self.engine.generate_hypotheses("Cross-angle test")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_no_discoveries_without_completed_paths(self):
        discs = self.engine.cross_angle_discover()
        self.assertEqual(len(discs), 0)

    def test_overlap_discovery(self):
        h1 = self.hyps[0]  # first_principles
        h2 = self.hyps[1]  # scientific
        p1 = self.engine.create_attack_path(h1.hypothesis_id, method="A")
        p2 = self.engine.create_attack_path(h2.hypothesis_id, method="B")
        self.engine.complete_attack_path(p1.path_id, findings=["Shared finding X"])
        self.engine.complete_attack_path(p2.path_id, findings=["Shared finding X"])
        discs = self.engine.cross_angle_discover()
        overlaps = [d for d in discs if d.discovery_type == "overlap"]
        self.assertGreaterEqual(len(overlaps), 1)

    def test_contradiction_discovery(self):
        h1 = self.hyps[0]
        h2 = self.hyps[1]
        p1 = self.engine.create_attack_path(h1.hypothesis_id, method="A")
        p2 = self.engine.create_attack_path(h2.hypothesis_id, method="B")
        self.engine.complete_attack_path(p1.path_id, findings=["This improves performance"])
        self.engine.complete_attack_path(p2.path_id, findings=["This worsens performance"])
        discs = self.engine.cross_angle_discover()
        contradictions = [d for d in discs if d.discovery_type == "contradiction"]
        self.assertGreaterEqual(len(contradictions), 1)

    def test_unique_discovery(self):
        h1 = self.hyps[0]
        p1 = self.engine.create_attack_path(h1.hypothesis_id, method="A")
        self.engine.complete_attack_path(p1.path_id, findings=[], unique_discoveries=["Only angle 1 sees this"])
        discs = self.engine.cross_angle_discover()
        unique = [d for d in discs if d.discovery_type == "unique_synthesis"]
        self.assertGreaterEqual(len(unique), 1)


class TestAntiGroupthink(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.engine = MultiAngleEngine(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_no_paths_low_risk(self):
        report = self.engine.verify_no_premature_consensus()
        self.assertEqual(report["groupthink_risk"], "no_data")

    def test_high_diversity_low_risk(self):
        hyps = self.engine.generate_hypotheses("Diversity test")
        # Create paths from 5 different angles
        for i, hyp in enumerate(hyps[:5]):
            path = self.engine.create_attack_path(hyp.hypothesis_id, method=f"method {i}")
            self.engine.complete_attack_path(path.path_id, findings=[f"finding {i}"])
        report = self.engine.verify_no_premature_consensus()
        self.assertEqual(report["angle_diversity"], 5)
        self.assertEqual(report["groupthink_risk"], "low")

    def test_low_diversity_high_risk(self):
        hyps = self.engine.generate_hypothenges if hasattr(self.engine, "generate_hypotheng") else None
        # Use same angle for all paths
        hyp = self.engine.generate_hypotheses("Same angle test")[0]
        for i in range(5):
            path = self.engine.create_attack_path(hyp.hypothesis_id, method=f"method {i}")
            self.engine.complete_attack_path(path.path_id, findings=[f"finding {i}"])
        report = self.engine.verify_no_premature_consensus()
        self.assertEqual(report["angle_diversity"], 1)
        self.assertEqual(report["groupthink_risk"], "high")


class TestAmbitionLevels(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.engine = MultiAngleEngine(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_8_levels(self):
        levels = self.engine.list_ambition_levels()
        self.assertEqual(len(levels), 8)
        self.assertEqual(levels[0].level, 1)
        self.assertEqual(levels[7].level, 8)

    def test_assess_level(self):
        level = self.engine.assess_ambition_level(
            1, evidence="Baseline measured: 128ms", metric="omega status cold start",
            baseline="128ms", target="<50ms"
        )
        self.assertTrue(level.achieved)
        self.assertEqual(level.name, "Optimization")

    def test_unachieved_without_evidence(self):
        level = self.engine.assess_ambition_level(4)
        self.assertFalse(level.achieved)

    def test_invalid_level(self):
        with self.assertRaises(ValueError):
            self.engine.assess_ambition_level(99)


class TestTenXChallenge(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.engine = MultiAngleEngine(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_challenge_structure(self):
        result = self.engine.ten_x_challenge(
            metric_name="CLI cold start",
            baseline_value=128.0,
            proposed_mechanism="Lazy imports + native C daemon",
            estimated_improvement=10.0,
        )
        self.assertEqual(result["baseline"], 128.0)
        self.assertEqual(result["baseline_plus_10x"], 1280.0)
        self.assertEqual(result["baseline_plus_100x"], 12800.0)
        self.assertEqual(result["status"], "hypothesis")


class TestRadicalSubtraction(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.engine = MultiAngleEngine(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_50_percent_reduction(self):
        components = [
            {"name": "dep_a", "is_required": False, "benefit_if_removed": "faster startup", "removal_cost": "low"},
            {"name": "dep_b", "is_required": False, "benefit_if_removed": "less memory", "removal_cost": "low"},
            {"name": "core", "is_required": True, "benefit_if_removed": "", "removal_cost": "high"},
        ]
        result = self.engine.radical_subtraction_analysis(components)
        self.assertTrue(result["achieves_50_percent"])
        self.assertEqual(result["total_components"], 3)
        self.assertEqual(result["removable_components"], 2)

    def test_warning_present(self):
        result = self.engine.radical_subtraction_analysis([])
        self.assertIn("Do not remove required behavior", result["warning"])


class TestLearningCycle(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.engine = MultiAngleEngine(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_cycle_increments(self):
        c1 = self.engine.learning_cycle_step()
        c2 = self.engine.learning_cycle_step()
        self.assertEqual(c1["cycle"], 1)
        self.assertEqual(c2["cycle"], 2)
        self.assertIn("expand", c1)
        self.assertIn("diversify", c1)
        self.assertIn("investigate", c1)
        self.assertIn("synthesize", c1)
        self.assertIn("verify", c1)


class TestStatus(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.engine = MultiAngleEngine(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_status_structure(self):
        status = self.engine.status()
        self.assertEqual(status["engine"], "multi_angle_ambition_protocol")
        self.assertEqual(status["angles_available"], 15)
        self.assertIn("groupthink_check", status)
        self.assertIn("ambition_levels", status)


class TestDefaultEngine(unittest.TestCase):
    def test_default_engine_creation(self):
        paths = get_paths(omega_home=tempfile.mkdtemp())
        engine = get_default_engine(paths)
        self.assertIsInstance(engine, MultiAngleEngine)
        engine2 = get_default_engine(paths)
        self.assertIs(engine, engine2)


if __name__ == "__main__":
    unittest.main()
