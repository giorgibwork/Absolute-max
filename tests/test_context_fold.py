"""Tests for omega_core.context_fold — observation masking + trajectory folding."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
import unittest

from omega_core import get_paths
from omega_core.context_fold import (
    fold_trajectory,
    list_folds,
    mask_observation,
    render_folded_context,
    unfold_trajectory,
)

SOURCE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "omega_core",
    "context_fold.py",
)


def _noisy_log() -> str:
    lines = [
        "INFO worker starting polling loop for queue alpha",
        "omega_core/engine.py:123:45 locator hit during boot",
    ]
    for i in range(300):
        lines.append(f"INFO worker heartbeat tick={i} queue=alpha item={i} status=waiting")
    lines.extend(
        [
            "Traceback (most recent call last):",
            '  File "omega_core/engine.py", line 123, in run',
            "    raise ValueError('boom-marker')",
            "ValueError: boom-marker exploded",
            "ERROR pipeline failed on shard omega_core/engine.py:123:45",
            "check https://example.com/traces/abc123 for details",
            "metrics elapsed=123ms cpu=87% tokens=4096",
            "PASS tests/test_engine.py:10 passed in 42ms",
            "FAIL tests/test_engine.py:99 boom-case",
            "exit code: 3",
        ]
    )
    return "\n".join(lines)


class TestMaskObservation(unittest.TestCase):
    def test_preserves_anchors_and_compresses_noisy_log_at_least_3x(self) -> None:
        raw = _noisy_log()
        result = mask_observation(raw)
        masked = result["masked_text"]
        self.assertEqual(result["raw_chars"], len(raw))
        self.assertEqual(result["masked_chars"], len(masked))
        self.assertGreaterEqual(result["raw_chars"] / result["masked_chars"], 3.0)
        self.assertAlmostEqual(result["ratio"], result["masked_chars"] / result["raw_chars"], places=5)
        self.assertLessEqual(result["masked_chars"], 1800)
        for expected in (
            "ValueError: boom-marker exploded",
            "Traceback (most recent call last):",
            "omega_core/engine.py:123:45",
            "https://example.com/traces/abc123",
            "123ms",
            "87%",
            "PASS tests/test_engine.py:10",
            "FAIL tests/test_engine.py:99",
            "exit code: 3",
        ):
            self.assertIn(expected, masked)
        self.assertIn("[... masked ", masked)
        self.assertIn("lines, full trace at ", masked)
        self.assertEqual(masked.count("[... masked "), 1)
        self.assertLessEqual(len(masked.splitlines()), 24)
        anchors = result["preserved_anchors"]
        self.assertTrue(any("omega_core/engine.py:123:45" in anchor for anchor in anchors))
        self.assertTrue(any("https://example.com/traces/abc123" in anchor for anchor in anchors))
        self.assertTrue(any("123ms" in anchor for anchor in anchors))
        self.assertTrue(any("ValueError: boom-marker" in anchor for anchor in anchors))
        self.assertIsNone(result["saved_path"])

    def test_mask_is_deterministic(self) -> None:
        raw = _noisy_log()
        first = mask_observation(raw)
        second = mask_observation(raw)
        self.assertEqual(first["masked_text"], second["masked_text"])
        self.assertEqual(first["preserved_anchors"], second["preserved_anchors"])

    def test_save_full_dir_writes_verbatim_trace_and_marker_references_it(self) -> None:
        raw = _noisy_log()
        with tempfile.TemporaryDirectory() as tmp:
            result = mask_observation(raw, save_full_dir=tmp)
            saved_path = result["saved_path"]
            self.assertIsNotNone(saved_path)
            self.assertTrue(os.path.isfile(saved_path))
            with open(saved_path, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), raw)
            self.assertIn(str(saved_path), result["masked_text"])

    def test_short_text_passes_through_unchanged(self) -> None:
        raw = "PASS omega_core/a.py:1:2 all good in 5ms\nsecond line\n"
        result = mask_observation(raw)
        self.assertEqual(result["masked_text"], raw)
        self.assertEqual(result["ratio"], 1.0)
        self.assertEqual(result["masked_chars"], result["raw_chars"])
        self.assertTrue(any("omega_core/a.py:1:2" in anchor for anchor in result["preserved_anchors"]))

    def test_empty_text(self) -> None:
        result = mask_observation("")
        self.assertEqual(result["masked_text"], "")
        self.assertEqual(result["raw_chars"], 0)
        self.assertEqual(result["masked_chars"], 0)
        self.assertEqual(result["ratio"], 1.0)
        self.assertEqual(result["preserved_anchors"], [])

    def test_custom_budgets_are_respected(self) -> None:
        raw = "\n".join(
            [f"spam line {i} " + "x" * 40 for i in range(80)]
            + ["ERROR custom-boom at omega_core/b.py:7:9"]
        )
        result = mask_observation(raw, max_lines=5, max_chars=200)
        self.assertIn("ERROR custom-boom", result["masked_text"])
        self.assertLessEqual(result["masked_chars"], 200)
        self.assertLessEqual(len(result["masked_text"].splitlines()), 5)
        self.assertGreaterEqual(result["raw_chars"] / result["masked_chars"], 3.0)


class TestFoldTrajectory(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="omega_fold_ut_")
        self.paths = get_paths(omega_home=self.tmp)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _db_path(self) -> str:
        return os.path.join(self.paths.state_dir, "context_folds.db")

    def test_fold_unfold_roundtrip_and_wal_persistence(self) -> None:
        raw = _noisy_log()
        result = fold_trajectory(
            "engine-boom investigation",
            raw,
            facts=["root cause was shard 7 timeout"],
            anchors=["omega_core/engine.py:123:45", "https://example.com/traces/abc123"],
            dead_ends=["restarting worker ruled out"],
            falsifier="rerun on clean shard 9 passes",
            conv_id="conv-a",
            paths=self.paths,
        )
        self.assertTrue(result["ok"])
        fold_id = result["fold_id"]
        self.assertTrue(fold_id.startswith("fold-"))
        card_markdown = result["card_markdown"]
        self.assertLessEqual(len(card_markdown), 1600)
        self.assertEqual(result["folded_chars"], len(card_markdown))
        self.assertEqual(result["raw_chars"], len(raw))
        self.assertAlmostEqual(
            result["compression_ratio"],
            result["folded_chars"] / result["raw_chars"],
            places=5,
        )
        self.assertGreaterEqual(result["raw_chars"] / result["folded_chars"], 3.0)
        for expected in (
            fold_id,
            "engine-boom investigation",
            "root cause was shard 7 timeout",
            "omega_core/engine.py:123:45",
            "https://example.com/traces/abc123",
            "restarting worker ruled out",
            "rerun on clean shard 9 passes",
            "dead_ends_ruled_out",
            "key_facts",
            "falsifier",
            "compression_ratio",
        ):
            self.assertIn(expected, card_markdown)
        card = result["card"]
        self.assertEqual(card["fold_id"], fold_id)
        self.assertEqual(card["label"], "engine-boom investigation")
        self.assertEqual(card["key_facts"], ["root cause was shard 7 timeout"])
        self.assertEqual(card["dead_ends_ruled_out"], ["restarting worker ruled out"])
        self.assertEqual(card["falsifier"], "rerun on clean shard 9 passes")
        self.assertEqual(card["unfold_handle"], fold_id)

        # Full verbatim unfold.
        unfolded = unfold_trajectory(fold_id, limit=len(raw) + 10, paths=self.paths)
        self.assertTrue(unfolded["ok"])
        self.assertEqual(unfolded["text"], raw)
        self.assertEqual(unfolded["raw_text"], raw)

        # Exact slicing semantics.
        sliced = unfold_trajectory(fold_id, start=10, limit=25, paths=self.paths)
        self.assertTrue(sliced["ok"])
        self.assertEqual(sliced["text"], raw[10:35])
        self.assertEqual(sliced["returned_chars"], 25)
        tail = unfold_trajectory(fold_id, start=len(raw) - 5, limit=4000, paths=self.paths)
        self.assertEqual(tail["text"], raw[-5:])
        beyond = unfold_trajectory(fold_id, start=len(raw) + 100, limit=10, paths=self.paths)
        self.assertEqual(beyond["text"], "")

        # WAL persistence across a brand-new raw sqlite3 connection,
        # with the exact schema from the spec.
        self.assertTrue(os.path.isfile(self._db_path()))
        con = sqlite3.connect(self._db_path())
        try:
            mode = con.execute("PRAGMA journal_mode;").fetchone()[0]
            self.assertEqual(str(mode).lower(), "wal")
            columns = [row[1] for row in con.execute("PRAGMA table_info(folds);").fetchall()]
            self.assertEqual(
                columns,
                [
                    "fold_id",
                    "conv_id",
                    "label",
                    "card_json",
                    "raw_text",
                    "raw_chars",
                    "folded_chars",
                    "compression_ratio",
                    "created_at",
                ],
            )
            row = con.execute(
                "SELECT conv_id, label, card_json, raw_text, raw_chars, folded_chars "
                "FROM folds WHERE fold_id = ?",
                (fold_id,),
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[0], "conv-a")
            self.assertEqual(row[1], "engine-boom investigation")
            self.assertEqual(json.loads(row[2])["fold_id"], fold_id)
            self.assertEqual(row[3], raw)
            self.assertEqual(row[4], len(raw))
            self.assertEqual(row[5], result["folded_chars"])
        finally:
            con.close()

    def test_auto_extraction_of_anchors_facts_and_dead_ends(self) -> None:
        raw = (
            "starting omega_core/engine.py:123:45 attempt-1\n"
            "ValueError: boom-marker exploded\n"
            "diagnostics at https://example.com/traces/abc123 in 42ms at 99%\n"
            "PASS omega_core/engine.py:1:1 done\n"
        )
        result = fold_trajectory("auto-label", raw, conv_id="conv-auto", paths=self.paths)
        self.assertTrue(result["ok"])
        card = result["card"]
        self.assertTrue(card["key_facts"])
        self.assertTrue(any("omega_core/engine.py:123:45" in anchor for anchor in card["anchors"]))
        self.assertTrue(any("https://example.com/traces/abc123" in anchor for anchor in card["anchors"]))
        self.assertTrue(any("42ms" in anchor for anchor in card["anchors"]))
        self.assertTrue(card["dead_ends_ruled_out"])
        self.assertTrue(any("ValueError: boom-marker" in item for item in card["dead_ends_ruled_out"]))
        self.assertIn(card["anchors"][0], result["card_markdown"])

    def test_explicit_empty_lists_override_auto_extraction(self) -> None:
        raw = "ValueError: boom at omega_core/engine.py:123:45 in 42ms https://example.com/x\n"
        result = fold_trajectory(
            "empty-override",
            raw,
            facts=[],
            anchors=[],
            dead_ends=[],
            conv_id="conv-empty",
            paths=self.paths,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["card"]["key_facts"], [])
        self.assertEqual(result["card"]["anchors"], [])
        self.assertEqual(result["card"]["dead_ends_ruled_out"], [])

    def test_huge_card_inputs_still_fit_1600_chars(self) -> None:
        raw = _noisy_log()
        result = fold_trajectory(
            "L" * 500,
            raw,
            facts=[f"fact number {i} " + "y" * 300 for i in range(20)],
            anchors=[f"omega_core/f{i}.py:{i}:1" for i in range(40)],
            dead_ends=[f"dead end {i} " + "z" * 300 for i in range(20)],
            falsifier="F" * 900,
            conv_id="conv-big",
            paths=self.paths,
        )
        self.assertTrue(result["ok"])
        self.assertLessEqual(len(result["card_markdown"]), 1600)
        self.assertLessEqual(result["folded_chars"], 1600)

    def test_list_folds_filters_by_conv_id_and_honours_limit(self) -> None:
        raw = _noisy_log()
        fold_trajectory("alpha-one", raw, conv_id="conv-a", paths=self.paths)
        fold_trajectory("alpha-two", raw, conv_id="conv-a", paths=self.paths)
        fold_trajectory("beta-one", raw, conv_id="conv-b", paths=self.paths)

        conv_a = list_folds("conv-a", paths=self.paths)
        self.assertEqual(len(conv_a), 2)
        self.assertEqual({row["label"] for row in conv_a}, {"alpha-one", "alpha-two"})
        for row in conv_a:
            self.assertEqual(row["conv_id"], "conv-a")
            self.assertEqual(row["raw_chars"], len(raw))
            self.assertGreater(row["folded_chars"], 0)
            self.assertLess(row["compression_ratio"], 1.0)
            self.assertEqual(row["card"]["fold_id"], row["fold_id"])

        self.assertEqual(len(list_folds(paths=self.paths)), 3)
        self.assertEqual(len(list_folds("conv-a", limit=1, paths=self.paths)), 1)
        self.assertEqual(list_folds("conv-missing", paths=self.paths), [])

    def test_unfold_missing_fold_returns_not_ok(self) -> None:
        result = unfold_trajectory("fold-doesnotexist", paths=self.paths)
        self.assertFalse(result["ok"])
        self.assertEqual(result["text"], "")

    def test_fold_ids_are_unique(self) -> None:
        raw = _noisy_log()
        first = fold_trajectory("same", raw, conv_id="conv-u", paths=self.paths)
        second = fold_trajectory("same", raw, conv_id="conv-u", paths=self.paths)
        self.assertNotEqual(first["fold_id"], second["fold_id"])
        self.assertEqual(len(list_folds("conv-u", paths=self.paths)), 2)


class TestRenderFoldedContext(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="omega_fold_render_ut_")
        self.paths = get_paths(omega_home=self.tmp)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_render_respects_budget_and_orders_by_fold_id_deterministically(self) -> None:
        raw = _noisy_log()
        fold_ids = []
        for index in range(3):
            made = fold_trajectory(
                f"branch-{index}",
                raw,
                facts=[f"branch {index} key fact alpha"],
                anchors=["omega_core/engine.py:123:45"],
                dead_ends=[f"branch {index} dead end"],
                falsifier=f"branch {index} falsifier",
                conv_id="conv-render",
                paths=self.paths,
            )
            fold_ids.append(made["fold_id"])

        rendered = render_folded_context("conv-render", paths=self.paths)
        self.assertTrue(rendered.startswith("<context_folds>"))
        self.assertTrue(rendered.endswith("</context_folds>"))
        self.assertLessEqual(len(rendered), 2400)
        positions = [rendered.index(fold_id) for fold_id in sorted(fold_ids)]
        self.assertEqual(positions, sorted(positions))
        for fold_id in fold_ids:
            self.assertIn(fold_id, rendered)
        self.assertIn("branch-0", rendered)
        self.assertEqual(rendered, render_folded_context("conv-render", paths=self.paths))

        small = render_folded_context("conv-render", budget_chars=300, paths=self.paths)
        self.assertLessEqual(len(small), 300)
        self.assertEqual(small, render_folded_context("conv-render", budget_chars=300, paths=self.paths))

        tiny = render_folded_context("conv-render", budget_chars=64, paths=self.paths)
        self.assertLessEqual(len(tiny), 64)

    def test_render_empty_conv(self) -> None:
        rendered = render_folded_context("conv-nothing", budget_chars=2400, paths=self.paths)
        self.assertTrue(rendered.startswith("<context_folds>"))
        self.assertTrue(rendered.endswith("</context_folds>"))
        self.assertLessEqual(len(rendered), 2400)


class TestSourceInvariants(unittest.TestCase):
    def test_no_bare_swallowed_exceptions_and_swallow_is_used(self) -> None:
        with open(SOURCE_PATH, encoding="utf-8") as handle:
            source = handle.read()
        bare = "except Exception:" + " pass"
        self.assertNotIn(bare, source)
        self.assertIsNone(re.search(r"except\s+Exception\s*:\s*\n\s*pass\b", source))
        self.assertIn("from omega_core.errors import swallow", source)
        self.assertIn("swallow(", source)
        self.assertIn("os.path.join(p.state_dir, 'context_folds.db')", source)
        self.assertIn("PRAGMA journal_mode=WAL", source)


if __name__ == "__main__":
    unittest.main()
