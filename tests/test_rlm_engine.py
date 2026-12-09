"""Offline unit tests for omega_core/rlm_engine.py (mocked LLM/Decision-1 only).

Covers: line-aware chunking, directory/file/PDF loading, BM25 prefiltering,
mocked Decision-1 noul-first reranking (including the trap where a chunk has
noul=0.02 but certainty=0.98 -- an obvious NO), mocked parallel free_compute
extraction at depth 1 and via NEED_DRILLDOWN depth-2 recursion, rlm_grep_map,
and the deterministic offline fallback. No network is ever touched: every
test either runs under an isolated OMEGA_HOME or patches the LLM callables.
"""
from __future__ import annotations

import os
import re
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from omega_core import omni_fetch, rlm_engine as rlm
from omega_core.rlm_engine import (
    _decision_confidence,
    load_source,
    prefilter_chunks,
    rlm_analyze,
    rlm_grep_map,
    smart_chunk,
)
from tests._isolation import IsolatedOmegaTest


@contextmanager
def _live_decision_env():
    """No OMEGA_HOME sandbox + a fake Gemini key (Decision-1 gate is open)."""
    with patch.dict(os.environ):
        os.environ.pop("OMEGA_HOME", None)
        os.environ["GEMINI_API_KEY"] = "test-key-not-real"
        yield


@contextmanager
def _no_omega_home():
    with patch.dict(os.environ):
        os.environ.pop("OMEGA_HOME", None)
        yield


def _chunk(cid: int, text: str, start: int = 1) -> dict:
    lines = text.count("\n") + 1 if text else 0
    return {
        "id": cid,
        "label": f"doc{cid}",
        "start_line": start,
        "end_line": start + lines - 1,
        "text": text,
        "chars": len(text),
    }


class TestSmartChunk(IsolatedOmegaTest):
    def test_line_numbers_and_exact_packing_no_overlap(self) -> None:
        text = "\n".join(f"line{i:02d}" for i in range(1, 10))  # 6 chars/line
        chunks = smart_chunk(text, chunk_chars=20, overlap=0, label="doc")
        self.assertEqual(
            [(c["start_line"], c["end_line"]) for c in chunks],
            [(1, 3), (4, 6), (7, 9)],
        )
        self.assertEqual([c["id"] for c in chunks], [0, 1, 2])
        self.assertTrue(all(c["label"] == "doc" for c in chunks))
        self.assertTrue(all(c["chars"] == len(c["text"]) <= 20 for c in chunks))
        self.assertEqual(chunks[0]["text"], "line01\nline02\nline03")

    def test_overlap_repeats_trailing_lines_and_covers_all(self) -> None:
        text = "\n".join(f"line{i:02d} content" for i in range(1, 21))
        chunks = smart_chunk(text, chunk_chars=60, overlap=20, label="notes")
        self.assertGreater(len(chunks), 3)
        covered: set[int] = set()
        for c in chunks:
            covered.update(range(c["start_line"], c["end_line"] + 1))
            self.assertLessEqual(c["chars"], 60)
        self.assertEqual(covered, set(range(1, 21)))
        # overlap: each later chunk starts at or before the previous chunk's end
        for prev, cur in zip(chunks, chunks[1:]):
            self.assertLessEqual(cur["start_line"], prev["end_line"])

    def test_long_line_hard_split(self) -> None:
        text = "short\n" + ("0123456789ABCDEFGHIJ12345") + "\nshort2"
        chunks = smart_chunk(text, chunk_chars=10, overlap=2, label="x")
        long_chunks = [c for c in chunks if c["start_line"] == 2]
        self.assertEqual(len(long_chunks), 3)
        self.assertEqual([c["chars"] for c in long_chunks], [10, 10, 9])
        self.assertTrue(all(c["end_line"] == 2 for c in long_chunks))
        joined = "".join(c["text"] for c in long_chunks)
        self.assertTrue(joined.startswith("01234567"))  # first piece intact
        self.assertTrue(long_chunks[-1]["text"].endswith("12345"))

    def test_empty_and_single_line(self) -> None:
        self.assertEqual(smart_chunk(""), [])
        self.assertEqual(smart_chunk("no newline here", chunk_chars=100), [
            {"id": 0, "label": "doc", "start_line": 1, "end_line": 1,
             "text": "no newline here", "chars": 15}
        ])

    def test_start_id_continues_across_segments(self) -> None:
        a = smart_chunk("a\nb", chunk_chars=100, label="a.txt")
        b = smart_chunk("c\nd", chunk_chars=100, label="b.txt", start_id=len(a))
        self.assertEqual(b[0]["id"], len(a))
        self.assertEqual(b[0]["label"], "b.txt")


class TestLoadSource(IsolatedOmegaTest):
    def test_raw_string(self) -> None:
        self.assertEqual(load_source("hello quantum world"), [("doc", "hello quantum world")])
        self.assertEqual(load_source("a / b raw sentence with spaces"), [("doc", "a / b raw sentence with spaces")])

    def test_text_file_suffixes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            for suffix in ("txt", "md", "log", "py", "json", "csv"):
                p = Path(td) / f"sample.{suffix}"
                p.write_text(f"content-{suffix}", encoding="utf-8")
                self.assertEqual(load_source(str(p)), [(f"sample.{suffix}", f"content-{suffix}")], suffix)
                self.assertEqual(load_source(p), [(f"sample.{suffix}", f"content-{suffix}")], suffix)

    def test_missing_path_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(load_source(os.path.join(td, "nope", "missing.txt")), [])
        self.assertEqual(load_source("missing-relative.txt"), [])

    def test_directory_collects_text_skips_binary_and_respects_max_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.txt").write_text("AAAA", encoding="utf-8")
            (root / "b.md").write_text("BBBBBB", encoding="utf-8")
            (root / "c.py").write_text("CCCCCCCC", encoding="utf-8")
            (root / "ignore.bin").write_text("BINARYDATA", encoding="utf-8")
            sub = root / "sub"
            sub.mkdir()
            (sub / "d.log").write_text("DD", encoding="utf-8")

            segs = load_source(str(root))
            self.assertEqual([label for label, _ in segs], ["a.txt", "b.md", "c.py", "sub/d.log"])

            capped = load_source(str(root), max_bytes=10)
            self.assertEqual(capped, [("a.txt", "AAAA"), ("b.md", "BBBBBB")])

    def test_segment_list_passthrough(self) -> None:
        segs = load_source([("one.txt", "first"), ("two.txt", "second")])
        self.assertEqual(segs, [("one.txt", "first"), ("two.txt", "second")])

    def test_pdf_via_mocked_extract_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "paper.pdf"
            p.write_bytes(b"%PDF-1.4 dummy")
            with patch.object(
                omni_fetch, "extract_pdf",
                return_value={"ok": True, "text": "pdf body quantum", "pages": 2},
            ) as mock_pdf:
                segs = load_source(str(p))
            self.assertEqual(segs, [("paper.pdf", "pdf body quantum")])
            mock_pdf.assert_called_once_with(str(p))

    def test_pdf_fetch_pdf_spelling_wins_over_extract_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "paper.pdf"
            p.write_bytes(b"%PDF-1.4 dummy")
            with patch.object(omni_fetch, "fetch_pdf", return_value="fetch-pdf text", create=True), \
                patch.object(omni_fetch, "extract_pdf", return_value={"text": "extract-pdf text"}) as mock_extract:
                segs = load_source(str(p))
            self.assertEqual(segs, [("paper.pdf", "fetch-pdf text")])
            mock_extract.assert_not_called()


class TestDecisionConfidence(IsolatedOmegaTest):
    def test_noul_wins_over_certainty_trap(self) -> None:
        # The canonical trap: obvious NO (noul=0.02) with certainty=0.98.
        self.assertEqual(_decision_confidence({"noul": 0.02, "confidence": 0.98}), 0.02)
        self.assertEqual(_decision_confidence({"noul": 0.95, "confidence": 0.95}), 0.95)
        self.assertEqual(_decision_confidence({"noul": 0.0, "confidence": 0.99}), 0.0)

    def test_certainty_alone_is_never_a_yes_probability(self) -> None:
        self.assertEqual(_decision_confidence({"confidence": 0.98}), 0.0)

    def test_numeric_and_missing(self) -> None:
        self.assertEqual(_decision_confidence(0.3), 0.3)
        self.assertEqual(_decision_confidence(None), 0.0)
        self.assertEqual(_decision_confidence({"probabilities": {"yes": 0.4}}), 0.4)


class TestPrefilterBM25(IsolatedOmegaTest):
    def setUp(self) -> None:
        super().setUp()
        self._orig_key = os.environ.pop("GEMINI_API_KEY", None)
        self.addCleanup(lambda: os.environ.__setitem__("GEMINI_API_KEY", self._orig_key) if self._orig_key else os.environ.pop("GEMINI_API_KEY", None))

    def _chunks(self) -> list[dict]:
        return [
            _chunk(0, "cooking pasta tomato basil recipe for dinner tonight"),
            _chunk(1, "quantum entanglement photon experiment laboratory measurement"),
            _chunk(2, "gardening soil seedlings spring watering plants sunlight"),
            _chunk(3, "quantum photon entanglement bell test research paper"),
        ]

    def test_bm25_ranks_relevant_first_and_truncates(self) -> None:
        chunks = self._chunks()
        out = prefilter_chunks(chunks, "quantum entanglement photon", top_k=2)
        self.assertEqual(len(out), 2)
        self.assertEqual({c["id"] for c in out}, {1, 3})
        self.assertIn(out[0]["id"], (1, 3))
        scores = [c["score"] for c in out]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertTrue(all(c["score"] > 0 for c in out))
        # caller's chunks are not mutated with scores
        self.assertNotIn("score", chunks[0])

    def test_empty_question_returns_first_top_k(self) -> None:
        out = prefilter_chunks(self._chunks(), "", top_k=2)
        self.assertEqual([c["id"] for c in out], [0, 1])

    def test_empty_chunks(self) -> None:
        self.assertEqual(prefilter_chunks([], "q?"), [])
        self.assertEqual(prefilter_chunks(None, "q?"), [])


class TestPrefilterDecision1(IsolatedOmegaTest):
    def setUp(self) -> None:
        super().setUp()
        self._orig_key = os.environ.pop("GEMINI_API_KEY", None)
        self.addCleanup(
            lambda: os.environ.__setitem__("GEMINI_API_KEY", self._orig_key)
            if self._orig_key else os.environ.pop("GEMINI_API_KEY", None)
        )

    def _trap_chunks(self) -> list[dict]:
        # Chunk 0 is BM25-bait: densest in query terms, so BM25 ranks it first.
        return [
            _chunk(0, "quantum entanglement photon quantum entanglement photon quantum entanglement photon extra"),
            _chunk(1, "quantum entanglement Bell test result confirms nonlocal correlation"),
            _chunk(2, "photon entanglement source brightness measured in laboratory"),
            _chunk(3, "cooking pasta tomato basil recipe dinner"),
        ]

    def test_noul_trap_reranks_and_filters(self) -> None:
        """noul=0.02 + certainty=0.98 must be treated as an explicit NO."""
        seen: dict = {}

        def fake_decide(input_text, questions, **kw):
            seen["input"] = input_text
            seen["questions"] = questions
            seen["kw"] = kw
            # Map probabilities by chunk *content* (pool order is BM25 order,
            # which the fake must not assume): trap=repeated terms, good=nonlocal.
            answers = {}
            for line in input_text.splitlines():
                m = re.match(r"\[C(\d+)\]", line)
                if not m:
                    continue
                key = f"c{m.group(1)}_relevant"
                if key not in questions:
                    continue
                if "nonlocal" in line:
                    answers[key] = {"noul": 0.95, "confidence": 0.95}
                elif "brightness" in line:
                    answers[key] = {"noul": 0.60, "confidence": 0.80}
                elif line.count("quantum entanglement photon") >= 2:
                    answers[key] = {"noul": 0.02, "confidence": 0.98}  # trap: certain NO
                else:
                    answers[key] = {"noul": 0.05, "confidence": 0.95}
            return {"ok": True, "answers": answers}

        with _live_decision_env(), patch("omega_core.rlm_engine.decide", side_effect=fake_decide) as mock_decide:
            out = prefilter_chunks(self._trap_chunks(), "quantum entanglement photon", top_k=2, use_decision1=True)
        mock_decide.assert_called_once()
        self.assertEqual(seen["kw"].get("model"), "gemini-decision-1")
        self.assertEqual(seen["kw"].get("cache_ttl"), 1800)
        self.assertIn("QUESTION: quantum entanglement photon", seen["input"])
        for i in range(4):
            self.assertIn(f"[C{i}]", seen["input"])
        self.assertTrue(all(q["type"] == "noul" for q in seen["questions"].values()))
        ids = [c["id"] for c in out]
        self.assertEqual(ids, [1, 2])  # trap chunk 0 filtered despite BM25 #1
        self.assertNotIn(0, ids)
        self.assertEqual(out[0]["score"], 0.95)
        self.assertEqual(out[0]["decision_prob"], 0.95)

    def test_certainty_only_answer_gets_no_credit(self) -> None:
        def fake_decide(input_text, questions, **kw):
            answers = {}
            for line in input_text.splitlines():
                m = re.match(r"\[C(\d+)\]", line)
                if not m:
                    continue
                key = f"c{m.group(1)}_relevant"
                if key not in questions:
                    continue
                if "nonlocal" in line:
                    answers[key] = {"noul": 0.90}
                elif "brightness" in line:
                    answers[key] = {"noul": 0.80}
                elif line.count("quantum entanglement photon") >= 2:
                    answers[key] = {"confidence": 0.99}  # no noul at all -> 0 signal
                else:
                    answers[key] = {"noul": 0.10}
            return {"ok": True, "answers": answers}

        with _live_decision_env(), patch("omega_core.rlm_engine.decide", side_effect=fake_decide):
            out = prefilter_chunks(self._trap_chunks(), "quantum entanglement photon", top_k=2)
        self.assertEqual([c["id"] for c in out], [1, 2])

    def test_decide_patch_on_decisions_module_honoured(self) -> None:
        def fake_decide(input_text, questions, **kw):
            return {"ok": True, "answers": {k: {"noul": 0.9} for k in questions}}

        with _live_decision_env(), patch("omega_core.decisions.decide", side_effect=fake_decide) as mock_decide:
            out = prefilter_chunks(self._trap_chunks(), "quantum entanglement photon", top_k=2)
        mock_decide.assert_called_once()
        self.assertEqual(len(out), 2)

    def test_skipped_in_omega_home_sandbox(self) -> None:
        # IsolatedOmegaTest sets OMEGA_HOME: Decision-1 must never fire.
        with patch("omega_core.rlm_engine.decide") as mock_decide, \
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key-not-real"}):
            out = prefilter_chunks(self._trap_chunks(), "quantum entanglement photon", top_k=2, use_decision1=True)
        mock_decide.assert_not_called()
        self.assertEqual(out[0]["id"], 0)  # pure BM25 order (trap chunk first)

    def test_skipped_without_gemini_key_and_when_disabled(self) -> None:
        with _no_omega_home(), patch("omega_core.rlm_engine.decide") as mock_decide:
            out = prefilter_chunks(self._trap_chunks(), "quantum entanglement photon", top_k=2)
        mock_decide.assert_not_called()
        self.assertEqual(out[0]["id"], 0)

        with _live_decision_env(), patch("omega_core.rlm_engine.decide") as mock_decide2:
            prefilter_chunks(self._trap_chunks(), "quantum entanglement photon", top_k=2, use_decision1=False)
        mock_decide2.assert_not_called()

    def test_skipped_for_two_or_fewer_chunks(self) -> None:
        with _live_decision_env(), patch("omega_core.rlm_engine.decide") as mock_decide:
            out = prefilter_chunks(self._trap_chunks()[:2], "quantum entanglement photon", top_k=2)
        mock_decide.assert_not_called()
        self.assertEqual(len(out), 2)

    def test_call_decision_1_patch_point_with_two_arg_signature(self) -> None:
        def fake_call(input_text, questions):  # no kwargs at all, direct answers dict
            answers = {}
            for line in input_text.splitlines():
                m = re.match(r"\[C(\d+)\]", line)
                if not m:
                    continue
                key = f"c{m.group(1)}_relevant"
                if "nonlocal" in line:
                    answers[key] = {"noul": 0.92, "confidence": 0.92}
                elif "brightness" in line:
                    answers[key] = {"noul": 0.55}
                else:
                    answers[key] = {"noul": 0.02, "confidence": 0.98}
            return answers

        with _live_decision_env(), patch("omega_core.rlm_engine._call_decision_1", side_effect=fake_call) as mock_call:
            out = prefilter_chunks(self._trap_chunks(), "quantum entanglement photon", top_k=2)
        mock_call.assert_called_once()
        self.assertEqual([c["id"] for c in out], [1, 2])

    def test_decision_failure_falls_back_to_bm25(self) -> None:
        with _live_decision_env(), patch(
            "omega_core.rlm_engine.decide", return_value={"ok": False, "error": "down"}
        ):
            out = prefilter_chunks(self._trap_chunks(), "quantum entanglement photon", top_k=2)
        self.assertEqual(out[0]["id"], 0)
        self.assertEqual(len(out), 2)


def _source_text() -> str:
    lines = []
    for i in range(1, 31):
        if i % 5 == 0:
            lines.append(f"line {i}: quantum entanglement photon experiment result alpha{i}")
        elif i % 5 == 2:
            lines.append(f"line {i}: cooking pasta tomato recipe step beta{i}")
        else:
            lines.append(f"line {i}: miscellaneous filler record gamma{i}")
    return "\n".join(lines)


class TestRlmAnalyzeOffline(IsolatedOmegaTest):
    def test_offline_extracts_line_numbered(self) -> None:
        res = rlm_analyze(_source_text(), "quantum entanglement photon experiment", chunk_chars=200, overlap=20, top_k=2, use_llm=False)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["mode"], "offline_extract")
        self.assertEqual(res["question"], "quantum entanglement photon experiment")
        self.assertEqual(res["total_chars"], len(_source_text()))
        self.assertGreater(res["total_chunks"], 2)
        self.assertEqual(res["kept_chunks"], 2)
        self.assertEqual(res["depth_used"], 1)
        self.assertIn("elapsed_ms", res)
        self.assertTrue(res["findings"])
        joined = "\n".join(f["extract"] for f in res["findings"])
        self.assertIn("quantum entanglement photon experiment", joined)
        self.assertRegex(joined, r"L\d+: line \d+: quantum entanglement")
        self.assertIn("quantum entanglement", res["answer"])
        for f in res["findings"]:
            self.assertEqual(set(f) >= {"chunk_id", "label", "lines", "score", "extract"}, True)
            self.assertEqual(len(f["lines"]), 2)

    def test_omega_home_forces_offline_even_with_use_llm(self) -> None:
        with patch("omega_core.rlm_engine.dispatch_parallel") as mock_dispatch:
            res = rlm_analyze(_source_text(), "quantum entanglement", chunk_chars=200, top_k=2, use_llm=True)
        mock_dispatch.assert_not_called()
        self.assertEqual(res["mode"], "offline_extract")
        self.assertTrue(res["ok"])

    def test_empty_source_never_raises(self) -> None:
        res = rlm_analyze("", "anything?", use_llm=False)
        self.assertFalse(res["ok"])
        self.assertEqual(res["findings"], [])
        self.assertEqual(res["answer"], "")
        self.assertEqual(res["total_chars"], 0)
        self.assertEqual(res["total_chunks"], 0)
        self.assertEqual(res["kept_chunks"], 0)
        self.assertEqual(res["mode"], "offline_extract")


class TestRlmAnalyzeLLM(IsolatedOmegaTest):
    def setUp(self) -> None:
        super().setUp()
        self._orig_key = os.environ.pop("GEMINI_API_KEY", None)
        self.addCleanup(
            lambda: os.environ.__setitem__("GEMINI_API_KEY", self._orig_key)
            if self._orig_key else os.environ.pop("GEMINI_API_KEY", None)
        )

    def test_depth1_parallel_extraction_via_rlm_alias(self) -> None:
        calls: list = []

        def fake_dispatch(tasks, role=None, timeout=None):
            calls.append((list(tasks), {"role": role, "timeout": timeout}))
            return {
                "ok": True,
                "passed": len(tasks),
                "total": len(tasks),
                "results": [
                    {"id": t["id"], "ok": True, "text": f"finding-{t['id']}: quantum evidence extracted"}
                    for t in tasks
                ],
            }

        with _no_omega_home(), patch("omega_core.rlm_engine.dispatch_parallel", side_effect=fake_dispatch):
            res = rlm_analyze(
                _source_text(), "quantum entanglement photon experiment",
                chunk_chars=200, overlap=20, top_k=2, role="fast", use_llm=True, timeout_s=7,
            )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["mode"], "llm_rlm")
        self.assertEqual(res["depth_used"], 1)
        self.assertEqual(res["kept_chunks"], 2)
        self.assertEqual(len(calls), 1)
        tasks, kw = calls[0]
        self.assertEqual(kw, {"role": "fast", "timeout": 7})
        self.assertEqual(len(tasks), 2)
        for t in tasks:  # real free_compute signature: role/timeout per task
            self.assertEqual(t["role"], "fast")
            self.assertEqual(t["timeout"], 7)
            self.assertIn("QUESTION: quantum entanglement photon experiment", t["prompt"])
            self.assertIn("NEED_DRILLDOWN", t["prompt"])
            self.assertIn("CHUNK_ID:", t["prompt"])
        self.assertEqual([f["chunk_id"] for f in res["findings"]], [t["id"] for t in tasks])
        self.assertIn("finding-", res["answer"])
        self.assertIn("quantum evidence extracted", res["findings"][0]["extract"])

    def test_dispatch_patch_on_free_compute_module_and_tasks_only_signature(self) -> None:
        def fake_dispatch(tasks):  # real dispatch_parallel shape: tasks only
            return {"ok": True, "results": [{"id": t["id"], "ok": True, "text": "fc-module extract"} for t in tasks]}

        with _no_omega_home(), patch("omega_core.free_compute.dispatch_parallel", side_effect=fake_dispatch):
            res = rlm_analyze("quantum entanglement photon result", "quantum entanglement", use_llm=True, timeout_s=5)
        self.assertEqual(res["mode"], "llm_rlm")
        self.assertEqual(res["findings"][0]["extract"], "fc-module extract")

    def test_dispatch_returning_plain_list_of_strings(self) -> None:
        def fake_dispatch(tasks):
            return [f"plain extract {i}" for i in range(len(tasks))]

        with _no_omega_home(), patch("omega_core.rlm_engine.dispatch_parallel", side_effect=fake_dispatch):
            res = rlm_analyze(_source_text(), "quantum entanglement photon", chunk_chars=200, top_k=2, use_llm=True)
        self.assertEqual(res["mode"], "llm_rlm")
        self.assertEqual(
            [f["extract"] for f in res["findings"]],
            ["plain extract 0", "plain extract 1"],
        )

    def test_llm_all_fail_falls_back_to_offline(self) -> None:
        def fake_dispatch(tasks, **kw):
            return {"ok": False, "passed": 0, "total": len(tasks),
                    "results": [{"id": t["id"], "ok": False, "text": ""} for t in tasks]}

        with _no_omega_home(), patch("omega_core.rlm_engine.dispatch_parallel", side_effect=fake_dispatch):
            res = rlm_analyze(_source_text(), "quantum entanglement photon", chunk_chars=200, top_k=2, use_llm=True)
        self.assertTrue(res["ok"], res)  # NEVER fails
        self.assertEqual(res["mode"], "offline_extract")
        self.assertIn("quantum entanglement", res["answer"])

    def test_llm_exception_falls_back_to_offline(self) -> None:
        with _no_omega_home(), patch(
            "omega_core.rlm_engine.dispatch_parallel", side_effect=RuntimeError("spawn boom")
        ):
            res = rlm_analyze(_source_text(), "quantum entanglement photon", chunk_chars=200, top_k=2, use_llm=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["mode"], "offline_extract")


class TestRlmAnalyzeDrilldown(IsolatedOmegaTest):
    def setUp(self) -> None:
        super().setUp()
        self._orig_key = os.environ.pop("GEMINI_API_KEY", None)
        self.addCleanup(
            lambda: os.environ.__setitem__("GEMINI_API_KEY", self._orig_key)
            if self._orig_key else os.environ.pop("GEMINI_API_KEY", None)
        )

    def _drill_source(self) -> tuple[str, int]:
        """60 short lines; line 8 carries the needle. Returns (text, needle_line)."""
        lines = []
        for i in range(1, 61):
            if i == 8:
                lines.append(f"line{i:02d} needle drill marker dense detail " + "x" * 24)
            else:
                lines.append(f"line{i:02d} filler detail record " + "x" * 24)
        return "\n".join(lines), 8

    def _fake_dispatch(self, calls: list):
        def fake(tasks, **kw):
            calls.append(list(tasks))
            results = []
            for t in tasks:
                prompt = t["prompt"]
                chunk_body = prompt.split("--- CHUNK TEXT START ---")[-1]  # not the QUESTION header
                if "DEPTH: 2" in prompt:
                    results.append({"id": t["id"], "ok": True, "text": "depth2 needle evidence found"})
                elif "needle drill marker" in chunk_body:
                    results.append({"id": t["id"], "ok": True,
                                    "text": "NEED_DRILLDOWN: too dense\nneedle detail needs finer look"})
                else:
                    results.append({"id": t["id"], "ok": True, "text": "normal extract"})
            return {"ok": True, "passed": len(tasks), "total": len(tasks), "results": results}
        return fake

    def test_depth2_recursion_on_need_drilldown(self) -> None:
        text, needle_line = self._drill_source()
        calls: list = []
        with _no_omega_home(), patch("omega_core.rlm_engine.dispatch_parallel", side_effect=self._fake_dispatch(calls)):
            res = rlm_analyze(
                text, "needle drill marker", chunk_chars=200, overlap=20,
                top_k=2, max_depth=2, use_llm=True, timeout_s=9,
            )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["mode"], "llm_rlm")
        self.assertEqual(res["depth_used"], 2)
        self.assertEqual(len(calls), 2)  # depth-1 pass + depth-2 spillover pass
        self.assertEqual(len(calls[0]), 2)  # top_k=2 chunks at depth 1
        depth2_tasks = calls[1]
        self.assertTrue(depth2_tasks)
        needle_task = next(
            t for t in calls[0]
            if "needle drill marker" in t["prompt"].split("--- CHUNK TEXT START ---")[-1]
        )
        needle_id = int(re.search(r"CHUNK_ID: (\d+)", needle_task["prompt"]).group(1))
        for t in depth2_tasks:
            self.assertIn("DEPTH: 2", t["prompt"])
            self.assertIn(f"PARENT_CHUNK_ID: {needle_id}", t["prompt"])
            self.assertIn("needle", t["prompt"])
        extracts = [f["extract"] for f in res["findings"]]
        self.assertIn("depth2 needle evidence found", extracts)
        drill = next(f for f in res["findings"] if f["extract"] == "depth2 needle evidence found")
        self.assertEqual(drill["chunk_id"], needle_id)
        self.assertLessEqual(drill["lines"][0], needle_line)
        self.assertGreaterEqual(drill["lines"][1], needle_line - 1)
        self.assertIn("depth2 needle evidence found", res["answer"])

    def test_max_depth_1_never_drills(self) -> None:
        text, _needle = self._drill_source()
        calls: list = []
        with _no_omega_home(), patch("omega_core.rlm_engine.dispatch_parallel", side_effect=self._fake_dispatch(calls)):
            res = rlm_analyze(
                text, "needle drill marker", chunk_chars=200, overlap=20,
                top_k=2, max_depth=1, use_llm=True, timeout_s=9,
            )
        self.assertEqual(len(calls), 1)
        self.assertEqual(res["depth_used"], 1)
        extracts = [f["extract"] for f in res["findings"]]
        self.assertTrue(any("needle detail needs finer look" in e for e in extracts))
        self.assertFalse(any("NEED_DRILLDOWN" in e for e in extracts))


class TestRlmGrepMap(IsolatedOmegaTest):
    def _log_file(self, td: str, name: str = "app.log") -> Path:
        lines = [
            "INFO start service",
            "DEBUG cache warm complete",
            "ERROR quantum-detector failed timeout after 30s",
            "context after error alpha detail",
            "INFO retry scheduled",
            "INFO service recovered",
            "ERROR second failure beta overflow",
            "tail line afterwards",
        ]
        p = Path(td) / name
        p.write_text("\n".join(lines), encoding="utf-8")
        return p

    def test_grep_map_context_windows_and_line_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = self._log_file(td)
            res = rlm_grep_map(str(p), "ERROR", "quantum detector failed timeout", context_lines=1)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["pattern"], "ERROR")
        self.assertEqual(res["match_count"], 2)
        self.assertEqual([m["line"] for m in res["matches"]], [3, 7])
        self.assertEqual(res["window_count"], 2)
        self.assertIn("quantum-detector failed", res["answer"])
        # original file line numbers survive into the window text
        self.assertIn("L3:", res["answer"] + "\n".join(f["extract"] for f in res["findings"]))

    def test_overlapping_windows_merge(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = self._log_file(td)
            res = rlm_grep_map(str(p), "ERROR|context after", "quantum detector", context_lines=1)
        self.assertEqual(res["match_count"], 3)
        self.assertEqual(res["window_count"], 2)  # lines 2-5 merged, 6-8 separate

    def test_no_matches(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = self._log_file(td)
            res = rlm_grep_map(str(p), "ZZZNOTFOUND", "quantum detector")
        self.assertFalse(res["ok"])
        self.assertEqual(res["match_count"], 0)
        self.assertEqual(res["findings"], [])
        self.assertEqual(res["answer"], "")

    def test_invalid_regex_treated_as_literal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "broken.log"
            p.write_text("first line\nbroken [ bracket here\nthird line", encoding="utf-8")
            res = rlm_grep_map(str(p), "[", "broken bracket")
        self.assertEqual(res["match_count"], 1)
        self.assertEqual(res["matches"][0]["line"], 2)

    def test_multiple_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p1 = self._log_file(td, "a.log")
            p2 = Path(td) / "b.log"
            p2.write_text("ERROR in second file\nother line", encoding="utf-8")
            res = rlm_grep_map([str(p1), str(p2)], "ERROR", "quantum detector", context_lines=0)
        self.assertEqual(res["match_count"], 3)
        self.assertEqual({m["label"] for m in res["matches"]}, {"a.log", "b.log"})

    def test_runs_rlm_analyze_on_matched_windows(self) -> None:
        fake_result = {
            "ok": True, "question": "quantum detector failed timeout", "total_chars": 10,
            "total_chunks": 1, "kept_chunks": 1, "depth_used": 1, "mode": "offline_extract",
            "findings": [{"chunk_id": 0, "label": "app.log", "lines": [1, 3], "score": 1.0, "extract": "mocked"}],
            "answer": "mocked answer", "elapsed_ms": 1.0,
        }
        with tempfile.TemporaryDirectory() as td:
            p = self._log_file(td)
            with patch.object(rlm, "rlm_analyze", return_value=dict(fake_result)) as mock_analyze:
                res = rlm_grep_map(str(p), "ERROR", "quantum detector failed timeout", context_lines=1)
        mock_analyze.assert_called_once()
        args, kwargs = mock_analyze.call_args
        segments = args[0]
        self.assertEqual(len(segments), 2)  # two matched windows, not the whole file
        joined = "\n".join(text for _label, text in segments)
        self.assertIn("L3: ERROR quantum-detector failed", joined)
        self.assertNotIn("INFO start service", joined)  # far-away lines filtered out
        self.assertEqual(kwargs.get("use_llm"), False)
        self.assertEqual(res["answer"], "mocked answer")
        self.assertEqual(res["match_count"], 2)


class TestRlmAnalyzeFileAndDir(IsolatedOmegaTest):
    def test_analyze_directory_source_offline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "notes.md").write_text(
                "# Notes\nquantum entanglement photon experiment confirmed\nfiller line\n",
                encoding="utf-8",
            )
            res = rlm_analyze(str(root), "quantum entanglement photon experiment", use_llm=False)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["findings"][0]["label"], "notes.md")
        self.assertIn("quantum entanglement", res["answer"])

    def test_analyze_file_source_offline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "exp.log"
            p.write_text("start\nquantum entanglement photon experiment result ok\nend", encoding="utf-8")
            res = rlm_analyze(str(p), "quantum entanglement experiment", use_llm=False)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["findings"][0]["label"], "exp.log")
        self.assertEqual(res["findings"][0]["lines"], [2, 2])


if __name__ == "__main__":
    unittest.main()
