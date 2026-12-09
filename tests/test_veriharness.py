"""Offline unit tests for omega_core/veriharness.py (temp-dir workspace, mocked LLM)."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from omega_core import veriharness as vh
from omega_core.veriharness import (
    challenge_consensus,
    extract_claims,
    probe_claim_in_workspace,
    resolve_disagreements,
    verify_output,
)


def _find(claims, kind):
    return [c for c in claims if c["kind"] == kind]


class _WorkspaceTestCase(unittest.TestCase):
    """Temp workspace with a real module + a test module; OMEGA_HOME sandboxed."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.ws = Path(self._tmpdir.name) / "ws"
        (self.ws / "omega_core").mkdir(parents=True)
        (self.ws / "tests").mkdir(parents=True)
        (self.ws / "omega_home").mkdir(parents=True)
        self.foo = self.ws / "omega_core" / "foo.py"
        self.foo.write_text(
            '"""Fixture module."""\n'
            "\n"
            "\n"
            "def compute_score(x):\n"
            "    return x + 1\n"
            "\n"
            "\n"
            "class Widget:\n"
            "    def render(self):\n"
            "        return 'ok'\n",
            encoding="utf-8",
        )
        (self.ws / "tests" / "test_foo.py").write_text(
            "def test_compute():\n    assert True\n", encoding="utf-8"
        )
        (self.ws / "tests" / "widget.py").write_text("# placeholder, no defs\n", encoding="utf-8")
        self._env = patch.dict(os.environ, {"OMEGA_HOME": str(self.ws / "omega_home")})
        self._env.start()
        self.addCleanup(self._env.stop)

    def probe_text(self, text):
        claims = extract_claims(text)
        return claims, [probe_claim_in_workspace(c, str(self.ws)) for c in claims]


class TestExtractClaims(_WorkspaceTestCase):
    def test_all_kinds_extracted(self) -> None:
        text = (
            "Updated omega_core/foo.py and ~/projects/bar.py in this change. "
            "See omega_core/foo.py:4 for the entry point. "
            "The `compute_score` function in omega_core/foo.py now works. "
            "Result: 24/24 tests pass with 0 errors and 100/100 checks at 98% coverage. "
            "Fixed the bug, removed the dead branch, verified the flow, and wired the hook."
        )
        claims = extract_claims(text)
        kinds = {c["kind"] for c in claims}
        self.assertTrue({"file_path", "line_ref", "symbol", "numeric", "action"} <= kinds, claims)

        line_refs = _find(claims, "line_ref")
        self.assertEqual(len(line_refs), 1, claims)
        self.assertEqual(line_refs[0]["file_path"], "omega_core/foo.py")
        self.assertEqual(line_refs[0]["line"], 4)

        self.assertIn("omega_core/foo.py", {c["file_path"] for c in _find(claims, "file_path")})
        self.assertIn("~/projects/bar.py", {c["file_path"] for c in _find(claims, "file_path")})

        symbols = _find(claims, "symbol")
        self.assertEqual([s["symbol"] for s in symbols], ["compute_score"])
        self.assertEqual(symbols[0]["file_path"], "omega_core/foo.py")

        numerics = _find(claims, "numeric")
        joined = " ".join(str(c["text"]) for c in numerics)
        self.assertIn("24/24", joined)
        self.assertIn("100/100", joined)
        self.assertIn("98%", joined)
        frac = next(c for c in numerics if c.get("numerator") == 24)
        self.assertEqual(frac["denominator"], 24)
        self.assertEqual(frac["unit"], "tests")
        pct = next(c for c in numerics if c.get("percent") == 98.0)
        self.assertEqual(pct["unit"], "%")
        counts = [c for c in numerics if c.get("count") == 0]
        self.assertEqual(len(counts), 1)
        self.assertEqual(counts[0]["unit"], "errors")

        actions = _find(claims, "action")
        self.assertEqual(len(actions), 2)  # one per sentence ("Updated ..." + "Fixed ...")
        all_verbs = {v for a in actions for v in a["verbs"]}
        self.assertIn("updated", all_verbs)
        self.assertIn("fixed", all_verbs)
        self.assertIn("removed", all_verbs)
        self.assertIn("verified", all_verbs)
        self.assertIn("wired", all_verbs)

    def test_line_ref_range_and_bare_filename(self) -> None:
        claims = extract_claims("Bug at foo.py:10-12 and in bar.py generally.")
        self.assertEqual(_find(claims, "line_ref")[0]["end_line"], 12)
        self.assertIn("bar.py", {c["file_path"] for c in _find(claims, "file_path")})

    def test_bare_line_word_anchored_to_sentence_file(self) -> None:
        claims = extract_claims("In omega_core/foo.py at line 7 the helper lives.")
        refs = _find(claims, "line_ref")
        self.assertEqual(len(refs), 1)
        self.assertEqual((refs[0]["file_path"], refs[0]["line"]), ("omega_core/foo.py", 7))

    def test_empty_and_none(self) -> None:
        self.assertEqual(extract_claims(""), [])
        self.assertEqual(extract_claims(None), [])
        self.assertEqual(extract_claims("   \n  "), [])
        self.assertEqual(extract_claims("Nothing testable here."), [])

    def test_dedupes_repeated_identical_claims(self) -> None:
        claims = extract_claims("See omega_core/foo.py and again omega_core/foo.py here.")
        self.assertEqual(len(_find(claims, "file_path")), 1)

    def test_backticked_file_is_not_a_symbol(self) -> None:
        claims = extract_claims("Edit `omega_core/foo.py` now.")
        self.assertEqual(_find(claims, "symbol"), [])
        self.assertEqual(len(_find(claims, "file_path")), 1)


class TestProbeWorkspace(_WorkspaceTestCase):
    def test_file_exists_verified_and_hallucinated_refuted(self) -> None:
        _, probes = self.probe_text("Updated omega_core/foo.py today.")
        self.assertEqual(probes[0]["status"], "VERIFIED")
        self.assertIn("exists", probes[0]["evidence"])

        _, probes = self.probe_text("Updated omega_core/ghost_missing.py today.")
        self.assertEqual(probes[0]["status"], "REFUTED")
        self.assertIn("not found", probes[0]["evidence"])

    def test_line_bounds_verified_and_out_of_range_refuted(self) -> None:
        n_lines = len(self.foo.read_text(encoding="utf-8").splitlines())
        _, probes = self.probe_text(f"Entry at omega_core/foo.py:{n_lines}.")
        self.assertEqual(probes[0]["status"], "VERIFIED")

        _, probes = self.probe_text("Entry at omega_core/foo.py:9999.")
        self.assertEqual(probes[0]["status"], "REFUTED")
        self.assertIn("out of range", probes[0]["evidence"])

        _, probes = self.probe_text("Entry at omega_core/nope.py:3.")
        self.assertEqual(probes[0]["status"], "REFUTED")
        self.assertIn("not found", probes[0]["evidence"])

    def test_symbol_ast_verified_and_hallucinated_refuted(self) -> None:
        _, probes = self.probe_text("The `compute_score` helper in omega_core/foo.py works.")
        sym = [p for p in probes if p["kind"] == "symbol"][0]
        self.assertEqual(sym["status"], "VERIFIED", sym)
        self.assertIn("AST", sym["evidence"])

        _, probes = self.probe_text("The `nonexistent_fn` helper in omega_core/foo.py works.")
        sym = [p for p in probes if p["kind"] == "symbol"][0]
        self.assertEqual(sym["status"], "REFUTED", sym)

        _, probes = self.probe_text("The `Widget.render` method in omega_core/foo.py works.")
        sym = [p for p in probes if p["kind"] == "symbol"][0]
        self.assertEqual(sym["status"], "VERIFIED", sym)

    def test_symbol_without_file_scans_workspace(self) -> None:
        claim = {"kind": "symbol", "symbol": "compute_score", "text": "compute_score", "value": "compute_score"}
        res = probe_claim_in_workspace(claim, str(self.ws))
        self.assertEqual(res["status"], "VERIFIED", res)

        claim["symbol"] = claim["value"] = claim["text"] = "totally_absent_symbol_xyz"
        res = probe_claim_in_workspace(claim, str(self.ws))
        self.assertEqual(res["status"], "UNVERIFIED", res)

    def test_numeric_unverified_and_action_probes(self) -> None:
        _, probes = self.probe_text("Result: 24/24 tests pass.")
        num = [p for p in probes if p["kind"] == "numeric"][0]
        self.assertEqual(num["status"], "UNVERIFIED")

        _, probes = self.probe_text("Fixed the bug in omega_core/foo.py.")
        act = [p for p in probes if p["kind"] == "action"][0]
        self.assertEqual(act["status"], "VERIFIED", act)  # associated file exists

        _, probes = self.probe_text("Fixed the bug in omega_core/ghost_missing.py.")
        act = [p for p in probes if p["kind"] == "action"][0]
        self.assertEqual(act["status"], "REFUTED", act)

    def test_manual_dict_and_string_claims(self) -> None:
        res = probe_claim_in_workspace(
            {"kind": "file_path", "file_path": "omega_core/foo.py", "text": "omega_core/foo.py", "value": "omega_core/foo.py"},
            str(self.ws),
        )
        self.assertEqual(res["status"], "VERIFIED")
        self.assertEqual(res["claim"]["kind"], "file_path")

        res = probe_claim_in_workspace("omega_core/foo.py:4", str(self.ws))
        self.assertEqual(res["status"], "VERIFIED", res)
        self.assertEqual(res["kind"], "line_ref")

    def test_syntax_broken_py_falls_back_to_regex(self) -> None:
        bad = self.ws / "omega_core" / "bad_syntax.py"
        bad.write_text("def broken(:\n    pass\n\ndef salvage_me():\n    return 1\n", encoding="utf-8")
        res = probe_claim_in_workspace(
            {"kind": "symbol", "symbol": "salvage_me", "file_path": "omega_core/bad_syntax.py",
             "text": "salvage_me", "value": "salvage_me"},
            str(self.ws),
        )
        self.assertEqual(res["status"], "VERIFIED", res)

    def test_probes_are_read_only(self) -> None:
        before = {
            str(p.relative_to(self.ws)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in self.ws.rglob("*") if p.is_file()
        }
        self.probe_text("Fixed omega_core/foo.py:9999 and `ghost_fn` in omega_core/foo.py.")
        self.probe_text("Updated omega_core/ghost_missing.py with 24/24 tests pass.")
        after = {
            str(p.relative_to(self.ws)): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in self.ws.rglob("*") if p.is_file()
        }
        self.assertEqual(before, after)


class TestResolveDisagreements(_WorkspaceTestCase):
    def test_file_conflict_resolved_by_ground_truth(self) -> None:
        res = resolve_disagreements(
            [
                "The real implementation lives in omega_core/widget.py.",
                "The real implementation lives in tests/widget.py.",
            ],
            str(self.ws),
            use_llm=False,
        )
        # omega_core/widget.py does not exist either in ws root; create-check:
        # tests/widget.py exists, omega_core/widget.py is hallucinated here.
        self.assertEqual(res["count"], 1, res)
        entry = res["resolutions"][0]
        self.assertEqual(entry["status"], "RESOLVED", entry)
        self.assertEqual(entry["winner"], "tests/widget.py")
        self.assertEqual(entry["winner_candidates"], [1])
        self.assertEqual(res["resolved_count"], 1)

    def test_line_conflict_resolved_by_bounds(self) -> None:
        res = resolve_disagreements(
            [
                "Entry point is at omega_core/foo.py:4.",
                "Entry point is at omega_core/foo.py:9999.",
            ],
            str(self.ws),
            use_llm=False,
        )
        self.assertEqual(res["count"], 1, res)
        entry = res["resolutions"][0]
        self.assertEqual(entry["status"], "RESOLVED", entry)
        self.assertEqual(entry["winner"], "omega_core/foo.py:4")
        self.assertEqual(entry["winner_candidates"], [0])

    def test_numeric_conflict_unresolved_offline(self) -> None:
        res = resolve_disagreements(
            ["Outcome: 24/24 tests pass.", "Outcome: 10/24 tests pass."],
            str(self.ws),
            use_llm=True,  # OMEGA_HOME set in setUp -> offline, no LLM
        )
        self.assertEqual(res["count"], 1, res)
        entry = res["resolutions"][0]
        self.assertEqual(entry["status"], "UNRESOLVED", entry)
        self.assertIsNone(entry["winner"])

    def test_no_conflict_and_single_candidate(self) -> None:
        res = resolve_disagreements(
            ["See omega_core/foo.py:4.", "Also see omega_core/foo.py:4."], str(self.ws), use_llm=False
        )
        self.assertEqual(res["count"], 0, res)
        self.assertEqual(res["resolutions"], [])

        res = resolve_disagreements(["Only one candidate here."], str(self.ws), use_llm=False)
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 0)

    def test_dict_candidates_accepted(self) -> None:
        res = resolve_disagreements(
            [{"text": "At omega_core/foo.py:4."}, {"answer": "At omega_core/foo.py:9999."}],
            str(self.ws),
            use_llm=False,
        )
        self.assertEqual(res["count"], 1, res)
        self.assertEqual(res["resolutions"][0]["status"], "RESOLVED")


class TestChallengeConsensus(_WorkspaceTestCase):
    def test_catches_unbacked_100_percent_fixed(self) -> None:
        text = "100% fixed, all tests pass with 0 errors and 100/100 checks."
        res = challenge_consensus(text, extract_claims(text), str(self.ws), use_llm=False)
        types = {c["challenge_type"] for c in res["challenges"]}
        self.assertIn("unbacked_numeric", types, res)
        self.assertGreaterEqual(res["high_severity"], 1)
        num_ch = next(c for c in res["challenges"] if c["challenge_type"] == "unbacked_numeric")
        self.assertIn("Re-run", num_ch["falsification_probe"])

    def test_backed_numeric_not_challenged(self) -> None:
        text = (
            "Ran `python3 -m unittest discover -s tests -v`, exit code 0. "
            "Outcome: 24/24 tests pass."
        )
        res = challenge_consensus(text, extract_claims(text), str(self.ws), use_llm=False)
        types = {c["challenge_type"] for c in res["challenges"]}
        self.assertNotIn("unbacked_numeric", types, res)

    def test_action_without_evidence_and_missing_edge_case(self) -> None:
        text = "Fixed the crash in omega_core/foo.py."
        res = challenge_consensus(text, extract_claims(text), str(self.ws), use_llm=False)
        types = {c["challenge_type"] for c in res["challenges"]}
        self.assertIn("unverified_action", types, res)
        self.assertIn("missing_edge_case_probe", types, res)

    def test_refuted_file_claim_challenged_high(self) -> None:
        text = "Updated omega_core/ghost_missing.py with the new parser."
        res = challenge_consensus(text, extract_claims(text), str(self.ws), use_llm=False)
        refuted = [c for c in res["challenges"] if c["challenge_type"] == "refuted_file"]
        self.assertEqual(len(refuted), 1, res)
        self.assertEqual(refuted[0]["severity"], "high")
        self.assertEqual(refuted[0]["probe_status"], "REFUTED")

    def test_clean_grounded_text_no_challenges(self) -> None:
        text = (
            "Ran `python3 -m unittest discover -s tests -v`, exit code 0. "
            "Fixed the crash in omega_core/foo.py (edge case: empty input regression test added)."
        )
        res = challenge_consensus(text, extract_claims(text), str(self.ws), use_llm=False)
        self.assertEqual(res["challenges"], [], res)


class TestVerifyOutput(_WorkspaceTestCase):
    def test_fully_verified(self) -> None:
        text = "The `compute_score` helper in omega_core/foo.py is at omega_core/foo.py:4."
        # line 4 exists (file has >=4 lines); symbol+file+line all probe VERIFIED.
        res = verify_output(text, workspace=str(self.ws), use_llm=False)
        self.assertEqual(res["verdict"], "VERIFIED", res)
        self.assertTrue(res["ok"])
        self.assertEqual(res["grounding_score"], 1.0)
        self.assertGreaterEqual(len(res["verified_claims"]), 3)
        self.assertEqual(res["refuted_claims"], [])
        self.assertIn("elapsed_ms", res)

    def test_hallucinated_file_refuted(self) -> None:
        res = verify_output("Updated omega_core/ghost_missing.py today.", workspace=str(self.ws), use_llm=False)
        self.assertEqual(res["verdict"], "REFUTED", res)
        self.assertFalse(res["ok"])
        # file_path claim + the "Updated ..." action claim anchored to it both refute.
        self.assertGreaterEqual(len(res["refuted_claims"]), 1)
        self.assertIn("file_path", {c["kind"] for c in res["refuted_claims"]})
        self.assertLess(res["grounding_score"], 1.0)

    def test_out_of_range_line_refuted(self) -> None:
        res = verify_output("Crash at omega_core/foo.py:9999.", workspace=str(self.ws), use_llm=False)
        self.assertEqual(res["verdict"], "REFUTED", res)

    def test_unbacked_100_percent_challenged(self) -> None:
        res = verify_output("100% fixed, all tests pass.", workspace=str(self.ws), use_llm=False)
        self.assertEqual(res["verdict"], "CHALLENGED", res)
        self.assertFalse(res["ok"])
        self.assertTrue(res["consensus_challenges"])
        self.assertEqual(res["grounding_score"], 0.0, res)

    def test_backed_fix_can_verify(self) -> None:
        text = (
            "Ran `python3 -m unittest discover -s tests -v`, exit code 0. "
            "Fixed the crash in omega_core/foo.py (edge case regression covered)."
        )
        res = verify_output(text, workspace=str(self.ws), use_llm=False)
        self.assertEqual(res["verdict"], "VERIFIED", res)

    def test_candidates_orchestrated(self) -> None:
        res = verify_output(
            "Entry point is at omega_core/foo.py:4.",
            workspace=str(self.ws),
            candidates=[
                "Entry point is at omega_core/foo.py:4.",
                "Entry point is at omega_core/foo.py:9999.",
            ],
            use_llm=False,
        )
        self.assertEqual(len(res["disagreement_resolutions"]), 1, res)
        self.assertEqual(res["disagreement_resolutions"][0]["status"], "RESOLVED")
        self.assertEqual(res["disagreement_resolutions"][0]["winner"], "omega_core/foo.py:4")

    def test_run_probes_false_skips_verification(self) -> None:
        res = verify_output(
            "Updated omega_core/foo.py today.", workspace=str(self.ws), run_probes=False, use_llm=False
        )
        self.assertEqual(res["verified_claims"], [], res)
        self.assertEqual(res["verdict"], "CHALLENGED")
        self.assertTrue(all("disabled" in p["evidence"] for p in res["probes"]))

    def test_empty_text(self) -> None:
        res = verify_output("", workspace=str(self.ws), use_llm=False)
        self.assertEqual(res["verdict"], "VERIFIED", res)
        self.assertEqual(res["grounding_score"], 1.0)
        self.assertEqual(res["claims"], [])


class TestMockedDecision1(_WorkspaceTestCase):
    def _live_env(self):
        # Empty OMEGA_HOME == not offline (bool("") is False).
        return patch.dict(os.environ, {"OMEGA_HOME": ""})

    def test_noul_first_polarity_helper(self) -> None:
        self.assertEqual(vh._decision_value({"noul": 0.2, "confidence": 0.99}), 0.2)
        self.assertEqual(vh._decision_value({"noul": 0.0, "confidence": 0.99}), 0.0)
        self.assertEqual(vh._decision_value({"confidence": 0.7}), 0.7)
        self.assertAlmostEqual(vh._decision_value({"probabilities": {"yes": 0.3}, "confidence": 0.9}), 0.3)
        self.assertEqual(vh._decision_value(None), 0.5)

    def test_challenge_decision1_low_grounding_noul_wins(self) -> None:
        seen = {}

        def fake_decide(input_text, questions, **kw):
            seen["questions"] = questions
            # Trap: confidence says 0.99 (certain YES) but noul=0.05 (grounded? NO).
            # Reading confidence first would miss the challenge entirely.
            return {"ok": True, "answers": {k: {"noul": 0.05, "confidence": 0.99} for k in questions}}

        text = "Outcome: 24/24 tests pass, 0 errors."
        with self._live_env(), patch("omega_core.veriharness.decide", side_effect=fake_decide):
            res = challenge_consensus(text, extract_claims(text), str(self.ws), use_llm=True)
        self.assertTrue(all(q["type"] == "noul" for q in seen["questions"].values()))
        self.assertIn("decision1", res["mode"])
        low = [c for c in res["challenges"] if c["challenge_type"] == "decision1_low_grounding"]
        self.assertTrue(low, res)
        self.assertTrue(res["decision_scores"])
        self.assertTrue(all(v == 0.05 for v in res["decision_scores"].values()), res["decision_scores"])

    def test_challenge_decision1_high_grounding_adds_nothing_extra(self) -> None:
        def fake_decide(input_text, questions, **kw):
            return {"ok": True, "answers": {k: {"noul": 0.95, "confidence": 0.05} for k in questions}}

        text = "Outcome: 24/24 tests pass."
        with self._live_env(), patch("omega_core.veriharness.decide", side_effect=fake_decide):
            res = challenge_consensus(text, extract_claims(text), str(self.ws), use_llm=True)
        # Deterministic challenge remains (Decision-1 can only add, never remove),
        # but no decision1_low_grounding challenge is fabricated.
        types = {c["challenge_type"] for c in res["challenges"]}
        self.assertNotIn("decision1_low_grounding", types)
        self.assertTrue(all(v == 0.95 for v in res["decision_scores"].values()))

    def test_resolve_decision1_tiebreak_picks_winner(self) -> None:
        def fake_decide(input_text, questions, **kw):
            answers = {}
            for k in questions:
                # v0 ("24/24") is genuinely correct on noul; v1 is trapped with
                # near-zero noul but 0.99 confidence.
                if k.startswith("q0"):
                    answers[k] = {"noul": 0.92, "confidence": 0.08}
                else:
                    answers[k] = {"noul": 0.03, "confidence": 0.99}
            return {"ok": True, "answers": answers}

        with self._live_env(), patch("omega_core.veriharness.decide", side_effect=fake_decide), \
            patch("omega_core.veriharness.run_free") as mock_rf:
            res = resolve_disagreements(
                ["Outcome: 24/24 tests pass.", "Outcome: 10/24 tests pass."],
                str(self.ws),
                use_llm=True,
            )
        mock_rf.assert_not_called()  # patched decide wins; real run_free never spawned
        self.assertEqual(res["count"], 1, res)
        entry = res["resolutions"][0]
        self.assertEqual(entry["status"], "RESOLVED", entry)
        self.assertEqual(entry["winner"], "24/24")
        self.assertEqual(entry["winner_candidates"], [0])

    def test_resolve_decide_patch_on_decisions_module_honoured(self) -> None:
        def fake_decide(input_text, questions, **kw):
            return {
                "ok": True,
                "answers": {
                    k: {"noul": 0.9 if k.startswith("q1") else 0.1} for k in questions
                },
            }

        with self._live_env(), patch("omega_core.decisions.decide", side_effect=fake_decide):
            res = resolve_disagreements(
                ["Outcome: 24/24 tests pass.", "Outcome: 10/24 tests pass."],
                str(self.ws),
                use_llm=True,
            )
        entry = res["resolutions"][0]
        self.assertEqual(entry["status"], "RESOLVED", entry)
        self.assertEqual(entry["winner"], "10/24")

    def test_challenge_run_free_critic_fallback(self) -> None:
        seen = {}

        def fake_run_free(prompt, **kw):
            seen["role"] = kw.get("role")
            seen["prompt"] = prompt
            return {"ok": True, "text": "CRITIC: 24/24 tests pass is unverified; no evidence was quoted. Probe: rerun pytest."}

        text = "Outcome: 24/24 tests pass."
        with self._live_env(), \
            patch("omega_core.veriharness.decide", return_value={"ok": False, "error": "offline"}), \
            patch("omega_core.veriharness.run_free", side_effect=fake_run_free):
            res = challenge_consensus(text, extract_claims(text), str(self.ws), use_llm=True)
        self.assertEqual(seen["role"], "critic")
        self.assertIn("24/24", seen["prompt"])
        self.assertIn("free_compute_critic", res["mode"])
        types = {c["challenge_type"] for c in res["challenges"]}
        self.assertIn("llm_critic_probe", types, res)
        self.assertIn("unverified", res["llm_probe_text"].lower())


class TestOfflineMode(_WorkspaceTestCase):
    def test_omega_home_never_calls_llm(self) -> None:
        def boom(*a, **kw):
            raise AssertionError("LLM must not be called in offline mode")

        with patch("omega_core.veriharness.decide", side_effect=boom) as mock_decide, \
            patch("omega_core.veriharness.run_free", side_effect=boom) as mock_rf:
            res = verify_output(
                "100% fixed omega_core/foo.py with 24/24 tests pass.",
                workspace=str(self.ws),
                candidates=["At omega_core/foo.py:4.", "At omega_core/foo.py:9999."],
                use_llm=True,
            )
            ch = challenge_consensus("Outcome: 24/24 tests pass.", None, str(self.ws), use_llm=True)
            rs = resolve_disagreements(
                ["Outcome: 24/24 tests pass.", "Outcome: 10/24 tests pass."], str(self.ws), use_llm=True
            )
        mock_decide.assert_not_called()
        mock_rf.assert_not_called()
        # Deterministic lanes still work fully offline.
        self.assertIn(res["verdict"], {"VERIFIED", "CHALLENGED", "REFUTED"})
        self.assertEqual(ch["mode"], "deterministic")
        self.assertEqual(rs["resolutions"][0]["status"], "UNRESOLVED")

    def test_use_llm_false_never_calls_llm_even_without_omega_home(self) -> None:
        def boom(*a, **kw):
            raise AssertionError("LLM must not be called when use_llm=False")

        with patch.dict(os.environ, {"OMEGA_HOME": ""}), \
            patch("omega_core.veriharness.decide", side_effect=boom) as mock_decide, \
            patch("omega_core.veriharness.run_free", side_effect=boom) as mock_rf:
            res = verify_output("Outcome: 24/24 tests pass.", workspace=str(self.ws), use_llm=False)
        mock_decide.assert_not_called()
        mock_rf.assert_not_called()
        self.assertEqual(res["verdict"], "CHALLENGED")


if __name__ == "__main__":
    unittest.main()
