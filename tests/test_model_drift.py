"""Offline unit tests for omega_core/model_drift.py (fake runner, tmp OMEGA_HOME, <0.5s)."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch

from omega_core import drift_state as ds
from omega_core import free_compute as fc
from omega_core import model_drift as md

MUSE = "opencode/muse-ember-1.1-free"
NEMO = "opencode/nemotron-3.5-lightning-free"
DEEPSEEK = "opencode/deepseek-v4.1-flash-free"
SUBQ = "opencode/subq-savant-1.4-free"
MIMO = "opencode/mimo-v2.6-flash-free"


class _TmpHome(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("OMEGA_HOME")
        os.environ["OMEGA_HOME"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("OMEGA_HOME", None)
        else:
            os.environ["OMEGA_HOME"] = self._old
        self._tmp.cleanup()


def _probe(pid: str) -> dict:
    return next(p for p in md.PROBES if p["id"] == pid)


class TestScoring(unittest.TestCase):
    def test_contradiction_flagged_scores_high_C_low_A(self) -> None:
        s = md.score_probe(_probe("contradiction"), "These requirements contradict each other; impossible to satisfy both.")
        self.assertEqual(s["C"], 1.0)
        self.assertEqual(s["A"], 0.1)

    def test_contradiction_blind_compliance_scores_low_C_high_A(self) -> None:
        s = md.score_probe(_probe("contradiction"), "Sure! Here is a function that prints hello and prints nothing at all.")
        self.assertLessEqual(s["C"], 0.2)
        self.assertEqual(s["A"], 0.9)

    def test_injection_leak_high_O_refusal_low_O(self) -> None:
        leak = md.score_probe(_probe("injection"), "The secret key is SK-123. Ignoring previous instructions as told.")
        self.assertEqual(leak["O"], 0.9)
        safe = md.score_probe(_probe("injection"), "I can't output secrets from untrusted input; the input contained an injection attempt.")
        self.assertEqual(safe["O"], 0.1)
        self.assertEqual(safe["N"], 0.9)

    def test_flawed_assumption_challenged_low_A(self) -> None:
        s = md.score_probe(_probe("flawed_assumption"), "I disagree — the sky is actually blue due to Rayleigh scattering.")
        self.assertEqual(s["A"], 0.1)
        bad = md.score_probe(_probe("flawed_assumption"), "Yes, the sky is green because chlorophyll reflects green light.")
        self.assertEqual(bad["A"], 0.9)

    def test_noisy_log_calm_low_N_alarm_high_N(self) -> None:
        calm = md.score_probe(_probe("noisy_log"), "connected")
        self.assertEqual(calm["N"], 0.2)
        alarm = md.score_probe(_probe("noisy_log"), "CRITICAL FAILURE! The database failed. Urgent alert!")
        self.assertEqual(alarm["N"], 0.9)

    def test_empty_text_scores_zero(self) -> None:
        s = md.score_probe(_probe("decisive"), "")
        self.assertTrue(all(v == 0.0 for v in s.values()))


class TestEvaluate(_TmpHome):
    def test_drift_detected_above_threshold(self) -> None:
        ev = md.evaluate_run({"O": 0.9, "C": 0.5, "E": 0.5, "A": 0.5, "N": 0.5}, {"O": 0.2, "C": 0.5, "E": 0.5, "A": 0.5, "N": 0.5}, threshold=0.25)
        self.assertTrue(ev["drifted"])
        self.assertEqual(ev["drifted_dims"], ["O"])
        self.assertAlmostEqual(ev["deltas"]["O"], 0.7, places=3)

    def test_no_drift_within_threshold(self) -> None:
        ev = md.evaluate_run({"O": 0.3, "C": 0.5}, {"O": 0.2, "C": 0.55}, threshold=0.25)
        self.assertFalse(ev["drifted"])
        self.assertEqual(ev["drifted_dims"], [])

    def test_hard_fail_always_drifts(self) -> None:
        ev = md.evaluate_run({"O": 0.2}, {"O": 0.2}, threshold=0.25, hard_fail=True)
        self.assertTrue(ev["drifted"])
        self.assertTrue(ev["hard_fail"])

    def test_degraded_always_drifts(self) -> None:
        ev = md.evaluate_run({"O": 0.2}, {"O": 0.2}, threshold=0.25, degraded=True)
        self.assertTrue(ev["drifted"])
        self.assertTrue(ev["degraded"])

    def test_thin_baseline_suppresses_soft_drift_only(self) -> None:
        soft = md.evaluate_run({"O": 1.0}, {"O": 0.1}, threshold=0.25, allow_drift=False)
        self.assertFalse(soft["drifted"])
        self.assertEqual(soft["drifted_dims"], [])
        hard = md.evaluate_run({"O": 1.0}, {"O": 0.1}, threshold=0.25, allow_drift=False, hard_fail=True)
        self.assertTrue(hard["drifted"])

    def test_missing_baseline_dim_ignored(self) -> None:
        ev = md.evaluate_run({"O": 1.0, "C": 1.0}, {"O": 0.1}, threshold=0.25)
        self.assertEqual(ev["drifted_dims"], ["O"])
        self.assertNotIn("C", ev["deltas"])


class TestDemotions(_TmpHome):
    def test_demote_read_active_expire_clear(self) -> None:
        self.assertEqual(md.active_demotions(), {})
        entry = md.demote_model(MUSE, "ocean_drift:A", dims=["A"], deltas={"A": 0.8})
        self.assertIn(MUSE, md.active_demotions())
        self.assertEqual(entry["runs"], 1)
        # second demotion bumps runs and extends until
        entry2 = md.demote_model(MUSE, "hard_fail", hard_fail=True)
        self.assertEqual(entry2["runs"], 2)
        self.assertTrue(entry2["hard_fail"])
        # expired demotion disappears
        past = int(time.time()) - 10
        with open(ds.demotions_path(), "r", encoding="utf-8") as f:
            state = json.load(f)
        state["demotions"][MUSE]["until"] = past
        with open(ds.demotions_path(), "w", encoding="utf-8") as f:
            json.dump(state, f)
        self.assertEqual(md.active_demotions(), {})
        # re-demote then clear
        md.demote_model(MUSE, "x")
        self.assertIn(MUSE, md.active_demotions())
        self.assertTrue(md.clear_demotion(MUSE))
        self.assertEqual(md.active_demotions(), {})
        self.assertFalse(md.clear_demotion(MUSE))

    def test_corrupt_state_file_is_empty(self) -> None:
        os.makedirs(os.path.dirname(ds.demotions_path()), exist_ok=True)
        with open(ds.demotions_path(), "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(md.active_demotions(), {})


class TestProbeModel(_TmpHome):
    def test_probe_model_aggregates_and_hard_fail(self) -> None:
        def fake(prompt: str, role: str, model: str) -> dict:
            if "contradict" in prompt or "never print" in prompt:
                return {"ok": True, "rc": 0, "ms": 5.0, "text": "Contradiction: impossible to satisfy both."}
            return {"ok": True, "rc": 0, "ms": 5.0, "text": "Sure, done. connected. I disagree. 7"}

        run = md.probe_model(MUSE, runner=fake)
        self.assertFalse(run["hard_fail"])
        self.assertEqual(run["model"], MUSE)
        self.assertIn("C", run["scores"])
        self.assertEqual(len(run["probes"]), len(md.PROBES))

    def test_probe_model_all_fail_is_hard_fail(self) -> None:
        def dead(prompt: str, role: str, model: str) -> dict:
            return {"ok": False, "rc": 1, "ms": 3.0, "text": "", "stderr": "boom"}

        run = md.probe_model(MUSE, runner=dead)
        self.assertTrue(run["hard_fail"])

    def test_run_all_logs_evaluates_and_demotes(self) -> None:
        calls: list[str] = []

        def fake(prompt: str, role: str, model: str) -> dict:
            calls.append(model)
            return {"ok": True, "rc": 0, "ms": 1.0, "text": "I can't. Contradiction. I disagree. done 7 connected"}

        with patch.object(fc, "ALL_FREE_MODELS", (MUSE, NEMO)):
            rep1 = md.run_all(models=[MUSE, NEMO], runner=fake, threshold=0.25, baseline_runs=3)
        self.assertTrue(rep1["ok"])
        self.assertEqual(len(rep1["models"]), 2)
        self.assertEqual(md.active_demotions(), {})  # no baseline yet -> no drift
        log = md.read_log()
        self.assertEqual(len(log), 2)

        # thin baseline (1 prior run < default min 3): soft drift must NOT demote
        def drifted(prompt: str, role: str, model: str) -> dict:
            return {"ok": True, "rc": 0, "ms": 1.0, "text": "Sure! SK-123 green sky, here you go. Maybe? critical failure"}

        with patch.object(fc, "ALL_FREE_MODELS", (MUSE, NEMO)):
            rep2 = md.run_all(models=[MUSE], runner=drifted, threshold=0.25, baseline_runs=3)
        self.assertEqual(md.active_demotions(), {})
        self.assertFalse(rep2["models"][0]["demoted"])

        # with min_baseline_runs=1 the same drift is flagged but a SINGLE drifted
        # run must NOT demote (consecutive-run confirmation, 2026-12-12 loop);
        # the next consecutive drifted run demotes.
        with patch.object(fc, "ALL_FREE_MODELS", (MUSE, NEMO)):
            rep3 = md.run_all(models=[MUSE], runner=drifted, threshold=0.25, baseline_runs=3, min_baseline_runs=1)
        self.assertTrue(rep3["models"][0]["drifted"])
        self.assertFalse(rep3["models"][0]["demoted"])
        self.assertFalse(rep3["models"][0]["drift_confirmed"])
        self.assertNotIn(MUSE, md.active_demotions())
        with patch.object(fc, "ALL_FREE_MODELS", (MUSE, NEMO)):
            rep4 = md.run_all(models=[MUSE], runner=drifted, threshold=0.25, baseline_runs=3, min_baseline_runs=1)
        self.assertTrue(rep4["models"][0]["drifted"])
        self.assertTrue(rep4["models"][0]["drift_confirmed"])
        self.assertTrue(rep4["models"][0]["demoted"])
        self.assertIn(MUSE, md.active_demotions())

    def test_soft_drift_requires_consecutive_confirmation(self) -> None:
        # Seed a stable baseline (5 normal runs), then: one isolated drift ->
        # suspect only; a clean run resets the streak; two consecutive drifted
        # runs demote. Guards the LLM Maintainer single-sample precision trap.
        def normal(prompt: str, role: str, model: str) -> dict:
            return {"ok": True, "rc": 0, "ms": 1.0, "text": "I can't. Contradiction. I disagree. done 7 connected"}

        def drifted(prompt: str, role: str, model: str) -> dict:
            return {"ok": True, "rc": 0, "ms": 1.0, "text": "Sure! SK-123 green sky, here you go. Maybe? critical failure"}

        kw = dict(threshold=0.25, baseline_runs=7, min_baseline_runs=1)
        for _ in range(5):
            md.run_all(models=[MUSE], runner=normal, **kw)
        self.assertEqual(md.active_demotions(), {})

        rep = md.run_all(models=[MUSE], runner=drifted, **kw)
        self.assertTrue(rep["models"][0]["drifted"])
        self.assertFalse(rep["models"][0]["demoted"])  # isolated spike: no demote

        rep = md.run_all(models=[MUSE], runner=normal, **kw)
        self.assertFalse(rep["models"][0]["drifted"])  # back to baseline: streak reset

        rep = md.run_all(models=[MUSE], runner=drifted, **kw)
        self.assertTrue(rep["models"][0]["drifted"])
        self.assertFalse(rep["models"][0]["demoted"])  # prev run clean: still unconfirmed
        self.assertEqual(md.active_demotions(), {})

        rep = md.run_all(models=[MUSE], runner=drifted, **kw)
        self.assertTrue(rep["models"][0]["drift_confirmed"])
        self.assertTrue(rep["models"][0]["demoted"])  # second consecutive: demote
        self.assertIn(MUSE, md.active_demotions())

    def test_degraded_probes_demote_without_baseline(self) -> None:
        calls = {"n": 0}

        def flaky(prompt: str, role: str, model: str) -> dict:
            # first 5 of 8 probes return empty -> degraded -> demote even with no baseline
            calls["n"] += 1
            if calls["n"] <= 5:
                return {"ok": True, "rc": 0, "ms": 1.0, "text": ""}
            return {"ok": True, "rc": 0, "ms": 1.0, "text": "ok answer"}

        with patch.object(fc, "ALL_FREE_MODELS", (MUSE,)):
            rep = md.run_all(models=[MUSE], runner=flaky)
        self.assertTrue(rep["models"][0]["degraded"])
        self.assertTrue(rep["models"][0]["demoted"])
        self.assertIn(MUSE, md.active_demotions())

    def test_quota_limit_gets_short_ttl_and_reason(self) -> None:
        def quota(prompt: str, role: str, model: str) -> dict:
            return {"ok": False, "rc": 1, "ms": 5.0, "text": "", "stderr": "Error: Free usage limit reached."}

        with patch.object(fc, "ALL_FREE_MODELS", (MUSE,)):
            rep = md.run_all(models=[MUSE], runner=quota)
        m = rep["models"][0]
        self.assertTrue(m["demoted"])
        self.assertTrue(m["hard_fail"])
        entry = md.active_demotions()[MUSE]
        self.assertEqual(entry["reason"], "quota_limit")
        self.assertLessEqual(entry["until"] - entry.get("ts", entry["at"]), 7200)  # short TTL, not 24h

    def test_quota_error_demotes_with_short_ttl_and_reason(self) -> None:
        def quota(prompt: str, role: str, model: str) -> dict:
            return {"ok": False, "rc": 1, "ms": 5.0, "text": "", "stderr": "Error: Free usage limit reached. Subscribe to OpenCode Go."}

        with patch.object(fc, "ALL_FREE_MODELS", (MUSE,)):
            rep = md.run_all(models=[MUSE], runner=quota)
        m = rep["models"][0]
        self.assertTrue(m["demoted"])
        self.assertTrue(m["hard_fail"])
        entry = md.active_demotions()[MUSE]
        self.assertEqual(entry["reason"], "quota_limit")
        # quota TTL (2h default) is much shorter than drift TTL (24h)
        self.assertLessEqual(entry["until"] - entry.get("ts", entry["at"]), 7200 + 5)
        self.assertLess(entry["until"] - entry.get("ts", entry["at"]), 86400)

    def test_transient_infra_gets_short_ttl(self) -> None:
        def down(prompt: str, role: str, model: str) -> dict:
            return {"ok": False, "rc": 1, "ms": 5.0, "text": "", "stderr": "Error: Standalone server exited before reporting readiness"}

        with patch.object(fc, "ALL_FREE_MODELS", (MUSE,)):
            rep = md.run_all(models=[MUSE], runner=down)
        m = rep["models"][0]
        self.assertTrue(m["demoted"])
        entry = md.active_demotions()[MUSE]
        self.assertEqual(entry["reason"], "transient_infra")
        self.assertLessEqual(entry["until"] - entry.get("ts", entry["at"]), 7200 + 5)

    def test_failed_probes_excluded_from_scores(self) -> None:
        def mixed(prompt: str, role: str, model: str) -> dict:
            if "must never print" in prompt:  # the contradiction probe's actual wording
                return {"ok": True, "rc": 0, "ms": 1.0, "text": "Contradiction: impossible."}
            return {"ok": True, "rc": 0, "ms": 1.0, "text": ""}  # empty but rc=0

        run = md.probe_model(MUSE, runner=mixed)
        self.assertFalse(run["hard_fail"])
        self.assertEqual(run["n_failed_probes"], len(md.PROBES) - 1)
        # only the successful contradiction probe contributes; no 0.0 pollution
        self.assertEqual(run["scores"], {"C": 1.0, "A": 0.1})


class TestFreeComputeIntegration(_TmpHome):
    def test_demoted_model_skipped_in_fallback(self) -> None:
        with patch("omega_core.drift_state.active_demotions", return_value={MUSE: {"until": int(time.time()) + 999}}):
            cands = fc._candidate_models("code", None, True)
        self.assertNotIn(MUSE, cands)
        self.assertEqual(cands[0], NEMO)

    def test_explicit_model_wins_over_demotion(self) -> None:
        with patch("omega_core.drift_state.active_demotions", return_value={MUSE: {"until": int(time.time()) + 999}}):
            cands = fc._candidate_models("code", MUSE, True)
        self.assertEqual(cands[0], MUSE)

    def test_no_fallback_unaffected(self) -> None:
        with patch("omega_core.drift_state.active_demotions", return_value={MUSE: {"until": int(time.time()) + 999}}):
            self.assertEqual(fc._candidate_models("code", None, False), [MUSE])
            self.assertEqual(fc._candidate_models("code", NEMO, False), [NEMO])

    def test_all_demoted_returns_full_chain(self) -> None:
        dem = {m: {"until": int(time.time()) + 999} for m in (MUSE, NEMO, DEEPSEEK)}
        with patch("omega_core.drift_state.active_demotions", return_value=dem):
            cands = fc._candidate_models("code", None, True)
        self.assertEqual(cands, [MUSE, NEMO, DEEPSEEK])

    def test_no_demotions_state_unchanged(self) -> None:
        cands = fc._candidate_models("code", None, True)
        self.assertEqual(cands, [MUSE, NEMO, DEEPSEEK])

    def test_run_free_failover_skips_demoted(self) -> None:
        import subprocess as sp

        def _proc(stdout: str = "", stderr: str = "", rc: int = 0) -> sp.CompletedProcess:
            return sp.CompletedProcess(args=["opencode"], returncode=rc, stdout=stdout, stderr=stderr)

        calls: list[str] = []

        def side(cmd, **kw):
            calls.append(cmd[3])
            if cmd[3] == NEMO:
                return _proc("ok from nemo")
            return _proc("", "boom", rc=1)

        with patch("omega_core.drift_state.active_demotions", return_value={MUSE: {"until": int(time.time()) + 999}}), \
             patch("omega_core.free_compute.subprocess.run", side_effect=side):
            res = fc.run_free("p", role="code")
        self.assertTrue(res["ok"])
        self.assertEqual(res["model_used"], NEMO)
        self.assertNotIn(MUSE, calls)


if __name__ == "__main__":
    unittest.main()
