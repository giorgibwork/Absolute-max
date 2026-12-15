"""Regression tests for Team 2 RSI fixes & upgrades across:
- exocortex/omega_arsenal.py
- omega_core/bayesian_engine.py
- omega_core/decision_engines.py
- omega_core/veriharness.py
- omega_core/wiring_audit.py
- omega_core/mutation_gate.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_EXO = os.path.join(_ROOT, "exocortex")
for _p in (_ROOT, _EXO):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import omega_arsenal  # noqa: E402
from omega_core import bayesian_engine as be  # noqa: E402
from omega_core import decision_engines as de  # noqa: E402
from omega_core import mutation_gate as mg  # noqa: E402
from omega_core import veriharness as vh  # noqa: E402
from omega_core import wiring_audit as wa  # noqa: E402


def _tmp_base() -> str:
    return os.environ.get("TMPDIR") or os.path.expanduser("~")


class _IsolatedApexCase(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = tempfile.mkdtemp(prefix="rsi-team2-", dir=_tmp_base())
        self.shared = os.path.join(self.iso, "shared")
        self.omega_home = os.path.join(self.iso, "omega_home")
        os.makedirs(self.shared, exist_ok=True)
        os.makedirs(self.omega_home, exist_ok=True)
        self._saved = {
            k: os.environ.get(k)
            for k in ("OMEGA_SHARED_ROOT", "OMEGA_HOME", "OMEGA_QUEUE")
        }
        os.environ["OMEGA_SHARED_ROOT"] = self.shared
        os.environ["OMEGA_HOME"] = self.omega_home
        os.environ["OMEGA_QUEUE"] = os.path.join(self.iso, "queue", "missions.json")

    def tearDown(self) -> None:
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.iso, ignore_errors=True)


class ApexAndBayesRegressionTests(_IsolatedApexCase):
    def test_apex_auto_records_verified_safe_verdict_into_observational_memory(self) -> None:
        res = omega_arsenal.apex("grow open source tooling revenue from Georgia", offline=True)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["om_recorded"], res)
        self.assertTrue(res["belief_id"], res)
        obs_path = os.path.join(self.shared, "om", "OBSERVATIONS.md")
        self.assertTrue(os.path.isfile(obs_path), obs_path)
        obs_text = Path(obs_path).read_text(encoding="utf-8")
        self.assertIn("Apex Play", obs_text)

        # Does NOT record when VeriHarness REFUTED
        res_ref = omega_arsenal.apex("Check 2000 * 3.5 = 8000 today", offline=True)
        self.assertFalse(res_ref["ok"])
        self.assertEqual(res_ref["verdict"], "REFUTED")
        self.assertFalse(res_ref["om_recorded"])

    def test_apex_all_survivors_ruin_vetoed_fails_closed(self) -> None:
        fake_alien = {
            "ok": True,
            "goal": "risk everything",
            "mode": "offline",
            "banned_consensus": ["a", "b", "c"],
            "hidden_defaults": ["d"],
            "axes": [],
            "survivors": [
                {
                    "move": "all-in gamble on 10x perp leverage",
                    "axis": "bad",
                    "mechanism": "borrow principal on margin",
                    "url": "",
                    "prior_p": 0.1,
                    "first_48h_test": "wager 100% of capital",
                }
            ],
            "kill_log": [{"option": "x", "why_killed": "y"}],
            "first_48h_test": "wager 100% of capital",
        }
        with mock.patch.object(omega_arsenal, "_run_alien", return_value=fake_alien):
            res = omega_arsenal.apex("risk everything", offline=True)
        self.assertFalse(res["ok"], res)
        self.assertTrue(res["ruin_veto_all"])
        self.assertTrue(res["ruin_blocked"])
        self.assertIsNone(res["winner"])
        self.assertIsNone(res["winning_play"])
        self.assertEqual(res["error"], "all_survivors_ruin_vetoed")
        self.assertFalse(res["om_recorded"])

    def test_ruin_check_no_substring_false_positives_and_catches_numeric_leverage_trap(self) -> None:
        safe = omega_arsenal._ruin_check_for_survivor("unleveraged principal-free savings", 0.5)
        self.assertEqual(safe["flag"], "SAFE", safe)
        self.assertFalse(safe["RUIN_VETO"])

        trap = omega_arsenal._ruin_check_for_survivor("wager 100% on 10x perp crypto", 0.5)
        self.assertTrue(trap["RUIN_VETO"], trap)
        self.assertEqual(trap["flag"], "RUIN_VETO")

        neg_ev = omega_arsenal._ruin_check_for_survivor("low probability long shot", 0.05)
        self.assertTrue(neg_ev["RUIN_VETO"], neg_ev)
        self.assertLess(neg_ev["time_average_growth_pct"], 0.0)

        in_test = omega_arsenal._ruin_check_for_survivor(
            "benign move", 0.5, first_48h_test="risk 1500 GEL on 5x leverage"
        )
        self.assertTrue(in_test["RUIN_VETO"], in_test)

    def test_ergodic_ruin_check_fails_closed_on_nan_and_inf(self) -> None:
        for bad_val in (float("nan"), float("inf"), float("-inf")):
            r1 = de.ergodic_ruin_check(
                [{"prob": 0.5, "return_mult": 0.5}, {"prob": 0.5, "return_mult": -0.2}],
                stake_fraction=bad_val,
                current_capital=2500.0,
                ruin_floor=2000.0,
            )
            self.assertFalse(r1["ok"], r1)
            self.assertTrue(r1["ruin_breached"])
            self.assertEqual(r1["verdict"], "REJECT_RUIN_FLOOR")

            r2 = de.ergodic_ruin_check(
                [{"prob": 0.5, "return_mult": bad_val}, {"prob": 0.5, "return_mult": 0.2}],
                stake_fraction=0.25,
                current_capital=2500.0,
                ruin_floor=2000.0,
            )
            self.assertFalse(r2["ok"], r2)
            self.assertTrue(r2["ruin_breached"])

    def test_eig_select_next_test_empty_likelihoods_scores_zero(self) -> None:
        res = de.eig_select_next_test(
            {"H1": 0.5, "H2": 0.5},
            [
                {"name": "fake_empty", "cost": 1.0, "likelihoods": {}},
                {
                    "name": "informative",
                    "cost": 1.0,
                    "likelihoods": {
                        "pos": {"H1": 0.85, "H2": 0.15},
                        "neg": {"H1": 0.15, "H2": 0.85},
                    },
                },
            ],
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["best_test"], "informative")
        empty_row = next(r for r in res["ranked_tests"] if r["name"] == "fake_empty")
        self.assertEqual(empty_row["eig_bits"], 0.0)

    def test_bayesian_h_other_unbypassable_on_scaled_priors_and_explicit_zero(self) -> None:
        scaled = be.bayesian_update(
            [{"id": "H1", "prior": 100}, {"id": "H2", "prior": 100}],
            [],
            use_decision1=False,
        )
        self.assertGreaterEqual(scaled["priors"]["H_other"], 0.08 - 1e-9)

        zero_explicit = be.bayesian_update(
            [{"id": "H1", "prior": 0.9}, {"id": "H_other", "prior": 0.0}],
            [],
            use_decision1=False,
        )
        self.assertGreaterEqual(zero_explicit["priors"]["H_other"], 0.08 - 1e-9)

    def test_minimax_kelly_stake_capped_at_risk_budget_above_ruin_floor(self) -> None:
        res = be.minimax_regret_and_kelly(
            ["play"],
            ["win", "lose"],
            {"win": 0.7, "lose": 0.3},
            {"play": {"win": 1000.0, "lose": -400.0}},
            bankroll=2500.0,
            ruin_floor=2000.0,
            kelly_fraction=0.5,
        )
        row = res["table"][0]
        self.assertFalse(row["vetoed"])
        self.assertLessEqual(row["kelly_stake"], 500.0)

        mult_res = be.minimax_regret_and_kelly(
            ["safe", "wipeout"],
            ["win", "lose"],
            {"win": 0.7, "lose": 0.3},
            {"safe": {"win": 0.1, "lose": -0.1}, "wipeout": {"win": 0.5, "lose": -0.9}},
            bankroll=2500.0,
            ruin_floor=2000.0,
            payoff_mode="multiplier",
        )
        self.assertIn("wipeout", mult_res["vetoed_options"])

        mm = omega_arsenal._run_minimax({
            "options": ["safe", "risky"],
            "states": ["good", "bad"],
            "state_probs": {"good": 0.6, "bad": 0.4},
            "payoff_matrix": {"safe": {"good": 100, "bad": -100}, "risky": {"good": 500, "bad": -800}},
        })
        self.assertIn("risky", mm["vetoed_options"])
        self.assertTrue(mm["kelly"]["risky"]["vetoed"])
        self.assertEqual(mm["kelly"]["risky"]["kelly_fraction"], 0.0)
        self.assertEqual(mm["kelly"]["risky"]["kelly_stake"], 0.0)

    def test_apex_live_preserves_evidence_and_enforces_negative_constraints(self) -> None:
        from omega_core import non_consensus_v2 as nc

        fake_live = {
            "ok": True,
            "banned_consensus": ["generic freelance"],
            "hidden_defaults": ["linear time billing"],
            "axes": [{"axis": "control_inversion", "angle": "repo audit", "query_en": "audit"}],
            "native_queries": {"zh": "", "ru": ""},
            "active_negative_constraints": [{"domain": "strategy", "banned": "cold email spam"}],
            "primary_evidence_count": 2,
            "kill_log": [],
            "survivors": [
                {
                    "move": "cold email spam campaign",
                    "axis": "outbound",
                    "mechanism": "send bulk cold email spam",
                    "url": "https://example.com/spam",
                    "first_48h_test": "send 100 emails",
                },
                {
                    "move": "automated github issue triage PRs",
                    "axis": "github",
                    "mechanism": "targeted repo automation",
                    "url": "https://github.com/org/repo",
                    "first_48h_test": "ship 1 reproducible patch",
                },
            ],
            "prosecutor_mode": "deterministic",
        }
        fake_vs = {
            "candidates": [
                {"label": "consensus head", "prior_p": 0.5, "mechanism": "m", "falsifier": "f"},
                {"label": "tail play", "prior_p": 0.1, "mechanism": "m", "falsifier": "f"},
            ],
            "alien_space_winner": {"label": "tail play", "prior_p": 0.1, "mechanism": "m", "falsifier": "f"},
        }
        with mock.patch.dict(os.environ, {"OMEGA_HOME": ""}), \
                mock.patch.object(nc, "run_non_consensus_v2", return_value=fake_live), \
                mock.patch.object(nc, "verbalized_sample_candidates", return_value=fake_vs):
            res = omega_arsenal.apex("grow engineering income", offline=False, record_memory=False)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["mode"], "live")
        self.assertTrue(res["kill_log"])
        self.assertEqual(res["winning_play"]["move"], "automated github issue triage PRs")
        vetoed = [s for s in res["scored_survivors"] if s.get("negative_constraint_veto")]
        self.assertEqual(len(vetoed), 1)
        self.assertTrue(vetoed[0]["RUIN_VETO"])

    def test_apex_and_verify_wire_veriharness_verify_output_and_math(self) -> None:
        v_bad = omega_arsenal.verify("Projected payout: 2000 * 3.5 = 8000 GEL.")
        self.assertFalse(v_bad["ok"])
        self.assertEqual(v_bad["verdict"], "REFUTED")
        self.assertFalse(v_bad["veriharness_ok"])
        self.assertTrue(v_bad["math_verification"]["refuted"])


class VeriHarnessAndIroncladRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.mkdtemp(prefix="rsi-vh-", dir=_tmp_base())
        self.ws = Path(self.td) / "ws"
        (self.ws / "omega_core").mkdir(parents=True)
        self.foo = self.ws / "omega_core" / "foo.py"
        self.foo.write_text(
            '"""Fixture."""\n'
            "import ast\n\n\n"
            "def compute_score(use_llm=False):\n"
            "    return ast.parse('1 + 1')\n\n\n"
            "class Widget:\n"
            "    def render(self):\n"
            "        return 'ok'\n",
            encoding="utf-8",
        )
        self._env = mock.patch.dict(os.environ, {"OMEGA_HOME": str(self.ws / "omega_home")})
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        shutil.rmtree(self.td, ignore_errors=True)

    def test_veriharness_absolute_path_line_ref_and_range_end_checked(self) -> None:
        abs_foo = str(self.foo)
        ok_res = vh.verify_output(f"See {abs_foo}:5 for details.", workspace=str(self.ws), use_llm=False)
        self.assertEqual(ok_res["verdict"], "VERIFIED", ok_res)

        range_ok = vh.verify_output("See omega_core/foo.py:1-5 for details.", workspace=str(self.ws), use_llm=False)
        self.assertEqual(range_ok["verdict"], "VERIFIED", range_ok)

        range_bad = vh.verify_output("See omega_core/foo.py:1-9999 for details.", workspace=str(self.ws), use_llm=False)
        self.assertEqual(range_bad["verdict"], "REFUTED", range_bad)

    def test_veriharness_tech_stack_and_protocol_tokens_not_falsely_refuted(self) -> None:
        res = vh.verify_output(
            "Built with Next.js and Node.js serving application/json over HTTP/1.1 and TLS/1.3.",
            workspace=str(self.ws),
            use_llm=False,
        )
        self.assertEqual(res["refuted_claims"], [], res)
        self.assertEqual(res["verdict"], "VERIFIED", res)

    def test_veriharness_symbol_class_scope_params_and_stdlib_attr(self) -> None:
        fake = vh.verify_output(
            "In omega_core/foo.py, `FakeClass.compute_score` handles it.",
            workspace=str(self.ws),
            use_llm=False,
        )
        self.assertEqual(fake["verdict"], "REFUTED", fake)

        real = vh.verify_output(
            "In omega_core/foo.py, `Widget.render`, `ast.parse`, and `use_llm` are used.",
            workspace=str(self.ws),
            use_llm=False,
        )
        self.assertEqual(real["verdict"], "VERIFIED", real)
        self.assertEqual(real["refuted_claims"], [])

    def test_veriharness_todo_evidence_cannot_spoof_consensus_challenge(self) -> None:
        res = vh.challenge_consensus(
            "TODO: run pytest later. omega_core/foo.py is 100% fixed; 99/99 tests pass.",
            workspace=str(self.ws),
            use_llm=False,
        )
        self.assertFalse(res["has_evidence"], res)
        types = {c["challenge_type"] for c in res["challenges"]}
        self.assertIn("unbacked_numeric", types, res)
        self.assertIn("absolute_overconfidence", types, res)

    def test_wiring_audit_commented_stub_param_shadow_and_guarded_swallow(self) -> None:
        proj = Path(self.td) / "wire_proj"
        (proj / "omega_core").mkdir(parents=True)
        (proj / "adapters" / "sub").mkdir(parents=True)

        (proj / "omega_core" / "comment_stub.py").write_text(
            "Foo = None  # stub\n\ndef run():\n    return Foo()\n",
            encoding="utf-8",
        )
        (proj / "omega_core" / "param_shadow.py").write_text(
            "Bar = None\n\ndef other(Bar):\n    return Bar()\n\ndef broken():\n    return Bar()\n",
            encoding="utf-8",
        )
        (proj / "omega_core" / "guarded_swallow.py").write_text(
            "Baz = None\n\ndef ok_fn():\n    if Baz is not None:\n        Baz()\n"
            "    try:\n        return [1]\n    except Exception:\n        return []\n",
            encoding="utf-8",
        )
        (proj / "adapters" / "sub" / "adapter_bad.py").write_text(
            "Qux = None\n\ndef call_q():\n    return Qux()\n",
            encoding="utf-8",
        )
        hits = wa.scan_dead_null_calls(str(proj))
        by_sym_kind = {(h["symbol"], h["kind"]) for h in hits}
        self.assertIn(("Foo", "dead_null_call"), by_sym_kind)
        self.assertIn(("Bar", "dead_null_call"), by_sym_kind)
        self.assertEqual([h for h in hits if h["symbol"] == "Bar" and h["line"] == 4], [])
        self.assertNotIn(("Baz", "silent_swallow"), by_sym_kind)
        self.assertIn(("Qux", "dead_null_call"), by_sym_kind)

    def test_mutation_gate_token_safety_farm_isolation_and_baseline_check(self) -> None:
        noise_src = (
            "import json\n\n"
            "def fmt(x):\n"
            "    rx = r'^- (?P<emoji>\\S+)'\n"
            "    return json.dumps(x, ensure_ascii=False)\n"
        )
        self.assertEqual(mg.generate_line_mutants(noise_src, None, max_mutants=8), [])

        op_src = (
            "def f(a, items, cmd):\n"
            "    if cmd == '':\n"
            "        return False\n"
            "    if a in items:\n"
            "        return True\n"
            "    return False\n"
        )
        muts = mg.generate_line_mutants(op_src, None, max_mutants=12)
        kinds = {m["kind"] for m in muts}
        self.assertIn("noop_guard_flip", kinds)
        self.assertIn("membership_flip", kinds)

        proj = Path(self.td) / "mut_proj"
        (proj / "exocortex").mkdir(parents=True)
        (proj / "omega_core").mkdir(parents=True)
        helper = proj / "exocortex" / "helper.py"
        helper.write_text("def flag():\n    return True\n", encoding="utf-8")
        (proj / "omega_core" / "caller.py").write_text(
            "import importlib.util\n"
            "from pathlib import Path\n"
            "def call_flag():\n"
            "    root = Path(__file__).resolve().parent.parent\n"
            "    spec = importlib.util.spec_from_file_location('helper', root / 'exocortex' / 'helper.py')\n"
            "    mod = importlib.util.module_from_spec(spec)\n"
            "    spec.loader.exec_module(mod)\n"
            "    return mod.flag()\n",
            encoding="utf-8",
        )
        (proj / "test_caller.py").write_text(
            "import unittest\n"
            "from omega_core.caller import call_flag\n"
            "class T(unittest.TestCase):\n"
            "    def test_f(self):\n"
            "        self.assertTrue(call_flag())\n",
            encoding="utf-8",
        )
        bad_base = mg.run_mutation_gate(
            str(helper),
            f"{sys.executable} -c \"import sys; sys.exit(2)\"",
            cwd=str(proj),
        )
        self.assertFalse(bad_base["ok"])
        self.assertEqual(bad_base.get("baseline_rc"), 2)

        good_res = mg.run_mutation_gate(
            str(helper),
            f"{sys.executable} -m unittest test_caller -v",
            max_mutants=2,
            timeout_s=30,
            cwd=str(proj),
        )
        self.assertTrue(good_res["ok"], good_res)
        self.assertEqual(good_res["kill_rate_pct"], 100.0)


if __name__ == "__main__":
    unittest.main()
