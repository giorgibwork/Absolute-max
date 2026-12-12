"""Tests for SciMARS — Shared Evidence Graph (arXiv:2611.12552)."""
import unittest
import tempfile

from omega_core.scimars import (
    SharedEvidenceGraph,
    EvidenceNode,
    EditorProposal,
    get_default_graph,
    VALID_NODE_TYPES,
    EDITOR_KINDS,
)
from omega_core import get_paths


class TestGraphWrites(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.g = SharedEvidenceGraph(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_record_node(self):
        r = self.g.record(
            node_type="finding", text="JA4 replaced JA3", origin="EXTERNAL",
            source_id="arxiv:2602.09606", confidence="externally_sourced", mission_id="m1",
        )
        self.assertIn("node_id", r)
        self.assertEqual(r["origin"], "EXTERNAL")

    def test_unknown_type_rejected(self):
        r = self.g.record(node_type="nonsense", text="x", origin="TOOL", source_id="s", confidence="inferred")
        self.assertIn("rejected", r)

    def test_unknown_origin_rejected(self):
        r = self.g.record(node_type="finding", text="x", origin="TRUSTME", source_id="s", confidence="inferred")
        self.assertIn("rejected", r)

    def test_external_cannot_be_written_as_system(self):
        # Provenance is preserved — recording EXTERNAL data keeps EXTERNAL origin
        r = self.g.record(node_type="finding", text="x", origin="WEB", source_id="s", confidence="inferred")
        self.assertEqual(r["origin"], "WEB")
        got = self.g.retrieve(mission_id=None, limit=5)
        self.assertEqual(got[0]["origin"], "WEB")

    def test_link_nodes(self):
        a = self.g.record(node_type="observation", text="A", origin="TOOL", source_id="s", confidence="directly_observed")["node_id"]
        b = self.g.record(node_type="finding", text="B", origin="TOOL", source_id="s", confidence="directly_observed")["node_id"]
        e = self.g.link(src=a, dst=b, rel="supports")
        self.assertEqual(e["rel"], "supports")


class TestHandoffPackets(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.g = SharedEvidenceGraph(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_handoff_carries_open_questions(self):
        self.g.record(node_type="unresolved_question", text="Why does X fail?", origin="TOOL", source_id="s", confidence="inferred", mission_id="m1")
        pkt = self.g.handoff_packet(mission_id="m1", role="worker2")
        self.assertEqual(pkt["open_questions_carried"], 1)
        self.assertEqual(pkt["fidelity"], "FULL")

    def test_empty_graph_is_partial(self):
        pkt = self.g.handoff_packet(mission_id="none", role="worker")
        self.assertEqual(pkt["fidelity"], "PARTIAL")

    def test_handoff_flags_external_data(self):
        self.g.record(node_type="finding", text="external claim", origin="WEB", source_id="web", confidence="unknown", mission_id="m1")
        pkt = self.g.handoff_packet(mission_id="m1", role="lead")
        self.assertTrue(pkt["has_external_data"])


class TestEditorProbeCompose(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.g = SharedEvidenceGraph(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_unknown_editor_rejected(self):
        r = self.g.propose_edit(editor_kind="vibes", component="x", change="y", rationale="z")
        self.assertIn("rejected", r)

    def test_propose_and_probe(self):
        p = self.g.propose_edit(editor_kind="role", component="worker", change="add pre-checks",
                                rationale="saw 3 premature completions", probe_metric="completion_rate")
        pid = p["proposal_id"]
        r = self.g.probe(pid, score=0.91, baseline=0.82)
        self.assertTrue(r["probe_passed"])
        self.assertEqual(r["status"], "probe_passed")

    def test_probe_fail_blocks_compose(self):
        p = self.g.propose_edit(editor_kind="coordination", component="handoff", change="merge steps", rationale="fewer rounds")
        self.g.probe(p["proposal_id"], score=0.5, baseline=0.8)
        c = self.g.compose("m1")
        self.assertFalse(c["harness_changed"])
        self.assertIn("fail-closed", c["reason"])

    def test_compose_selects_best_per_component(self):
        p1 = self.g.propose_edit(editor_kind="role", component="worker", change="plan A", rationale="r1")
        p2 = self.g.propose_edit(editor_kind="role", component="worker", change="plan B", rationale="r2")
        self.g.probe(p1["proposal_id"], score=0.90, baseline=0.80)
        self.g.probe(p2["proposal_id"], score=0.95, baseline=0.80)
        c = self.g.compose("m1")
        self.assertTrue(c["harness_changed"])
        self.assertEqual(len(c["selected"]), 1)  # one winner per component
        self.assertEqual(c["selected"][0]["change"], "plan B")

    def test_reflector_lesson(self):
        p = self.g.propose_edit(editor_kind="memory_policy", component="retrieval", change="top-k by support", rationale="bloat")
        self.g.probe(p["proposal_id"], score=0.9, baseline=0.8)
        c = self.g.compose("m1")
        rid = c["round_id"]
        r = self.g.reflect(rid, "Support-ranked retrieval beats recency for this family.")
        self.assertTrue(r["updated"])
        rounds = self.g.list_rounds()
        self.assertEqual(rounds[0]["reflector_lesson"], "Support-ranked retrieval beats recency for this family.")


class TestStats(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.paths = get_paths(omega_home=self.tmpdir)
        self.g = SharedEvidenceGraph(self.paths)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_stats(self):
        self.g.record(node_type="finding", text="x", origin="TOOL", source_id="s", confidence="inferred")
        st = self.g.stats()
        self.assertEqual(st["graph_nodes"], 1)
        self.assertEqual(st["proposals"], 0)


class TestSingleton(unittest.TestCase):
    def test_default_graph(self):
        import omega_core.scimars as m
        m._default = None
        a = m.get_default_graph()
        b = m.get_default_graph()
        self.assertIs(a, b)


if __name__ == "__main__":
    unittest.main()