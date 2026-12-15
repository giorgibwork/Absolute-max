"""Autonomy wiring regressions: router defaults, Singularity routes, live skills.

Covers the DeepSeek-1214 hostile-audit smoking guns:
- OMEGA_VERBOSE_ROUTER defaults ON (opt-out only with explicit "0")
- coding -> omega build, strategy -> omega apex, memory -> omega om query,
  persist -> omega persist
- jit_hydrate_memories returns installed skills with zero TypeError
  (SkillForge=None bug permanently dead)
- route_attention_heads("wire the os autonomously") is active
- omega-enforce.js mtime cache refreshes + injects <observational_memory>
- plan_build_loop persists trajectories only outside temp dirs
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest

from omega_core import get_paths
from omega_core.attention_heads import route_attention_heads
from omega_core.plan_build_loop import BuildPlan, _persist_build_trajectory
from omega_core.router import (
    _match_installed_skills,
    classify_user_intent,
    jit_hydrate_memories,
    route_invocation,
)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENFORCE_PLUGIN = os.path.expanduser("~/.config/opencode/plugins/omega-enforce.js")
_UNSET = object()


class _TempPathsCase(unittest.TestCase):
    def setUp(self) -> None:
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        self.dir = tempfile.mkdtemp(prefix="autonomy_wiring_", dir=base)
        self.paths = get_paths(omega_home=os.path.join(self.dir, "oh"))

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def _route_text(self, user_input: str, conv_id: str, verbose=_UNSET) -> str:
        saved = os.environ.get("OMEGA_VERBOSE_ROUTER", _UNSET)
        try:
            if verbose is _UNSET:
                os.environ.pop("OMEGA_VERBOSE_ROUTER", None)
            else:
                os.environ["OMEGA_VERBOSE_ROUTER"] = verbose  # type: ignore[assignment]
            out = route_invocation(
                {"conversationId": conv_id, "lastUserInput": user_input},
                paths=self.paths,
            )
        finally:
            if saved is _UNSET:
                os.environ.pop("OMEGA_VERBOSE_ROUTER", None)
            else:
                os.environ["OMEGA_VERBOSE_ROUTER"] = saved  # type: ignore[assignment]
        return json.dumps(out)


class TestRouterAutonomyDefaults(_TempPathsCase):
    def test_router_emits_directives_by_default(self) -> None:
        text = self._route_text("please build and fix the coding bug", "autonomy_default1")
        self.assertIn("[Omega->CODING]", text)
        self.assertIn("omega build", text)

    def test_router_respects_explicit_opt_out(self) -> None:
        text = self._route_text(
            "please build and fix the coding bug", "autonomy_optout1", verbose="0"
        )
        self.assertNotIn("[Omega->CODING]", text)


class TestSingularityRoutes(unittest.TestCase):
    def _directives(self, prompt: str) -> dict[str, str]:
        return {r["intent"]: r["directive"] for r in classify_user_intent(prompt)}

    def test_coding_routes_to_omega_build_and_sandbox(self) -> None:
        d = self._directives("build and fix this code please")
        self.assertIn("CODING", d)
        self.assertIn("omega build", d["CODING"])
        self.assertIn("omega sandbox", d["CODING"])

    def test_strategy_routes_to_apex_and_sniper(self) -> None:
        d = self._directives("what strategy should we use to monetize this business and get clients and deals?")
        self.assertIn("APEX_STRATEGY", d)
        self.assertIn("omega apex", d["APEX_STRATEGY"])
        self.assertIn("omega sniper list", d["APEX_STRATEGY"])

    def test_memory_routes_to_om_query(self) -> None:
        d = self._directives("remember, what did we decide earlier? show past context and history")
        self.assertIn("OM_MEMORY", d)
        self.assertIn("omega om query", d["OM_MEMORY"])
        self.assertIn("omega mind context", d["OM_MEMORY"])

    def test_persist_routes_to_persist_mode(self) -> None:
        d = self._directives("use persistent mode, keep going until done, don't stop until verified")
        self.assertIn("PERSIST", d)
        self.assertIn("omega persist", d["PERSIST"])
        self.assertIn("verify gate", d["PERSIST"])


@unittest.skipUnless(
    os.path.isdir(os.path.expanduser("~/.gemini/config/skills")),
    "installed skills dir missing",
)
class TestLiveSkillMatcher(_TempPathsCase):
    def test_jit_hydrate_returns_installed_skills_without_typeerror(self) -> None:
        prompt = "omega autonomous goal build coding verify mission wire the os"
        cards = _match_installed_skills(prompt, limit=3)
        self.assertTrue(cards)
        self.assertTrue(
            {c["skill_id"] for c in cards}
            & {"attentionheads-full", "goal-os", "omega-unified-os"}
        )
        for card in cards:
            self.assertIn("skill_id", card)
            self.assertIn("utility_score", card)
            self.assertIn("procedure", card)
        # The old SkillForge=None call raised TypeError here; it must not.
        text, _keys, skills = jit_hydrate_memories(prompt, self.paths)
        self.assertTrue(skills)
        self.assertIn("<jit_forged_skills>", text)


class TestAttentionHeadsSystemsCoverage(unittest.TestCase):
    def test_wire_os_autonomously_activates(self) -> None:
        self.assertIs(route_attention_heads("wire the os autonomously")["active"], True)

    def test_make_everything_perfect_autonomous_activates(self) -> None:
        self.assertTrue(route_attention_heads("make everything perfect and autonomous")["active"])

    def test_coding_debug_architecture_activates(self) -> None:
        self.assertTrue(route_attention_heads("debug this coding system architecture")["active"])


class TestEnforcePluginMtimeCache(unittest.TestCase):
    def test_mtime_refresh_and_observational_injection_via_node(self) -> None:
        self.assertTrue(shutil.which("node"), "node required")
        self.assertTrue(os.path.isfile(ENFORCE_PLUGIN), f"missing plugin {ENFORCE_PLUGIN}")
        base = os.environ.get("TMPDIR") or tempfile.gettempdir()
        work = tempfile.mkdtemp(prefix="enforce_js_", dir=base)
        try:
            mind_path = os.path.join(work, "MIND_MODEL.md")
            obs_path = os.path.join(work, "OBSERVATIONS.md")
            home = os.path.join(work, "home")
            os.makedirs(home, exist_ok=True)
            with open(mind_path, "w", encoding="utf-8") as f:
                f.write("MIND V1 marker text\n")
            with open(obs_path, "w", encoding="utf-8") as f:
                f.write("OBSERVATIONS tail marker line\n")
            harness = (
                'import plugin, { liveObservationalMemory } from "__PLUGIN__";\n'
                'import fs from "node:fs";\n'
                "let captured = null;\n"
                "const ctx = { session: { hook: async (name, fn) => { captured = fn; } } };\n"
                "await plugin.setup(ctx);\n"
                "const fire = () => { const ev = { system: [] }; captured(ev); "
                "return ev.system.map((x) => x.text).join('\\n'); };\n"
                "const first = fire();\n"
                f'fs.writeFileSync({json.dumps(mind_path)}, "MIND V2 changed marker\\n");\n'
                f"const future = new Date(Date.now() + 5000);\n"
                f"fs.utimesSync({json.dumps(mind_path)}, future, future);\n"
                "const second = fire();\n"
                "const again = fire();\n"
                "console.log(JSON.stringify({ first, second, sameMtimeIdentical: again === second, "
                "obs: liveObservationalMemory() }));\n"
            ).replace("__PLUGIN__", ENFORCE_PLUGIN)
            harness_path = os.path.join(work, "h.mjs")
            with open(harness_path, "w", encoding="utf-8") as f:
                f.write(harness)
            env = {
                **os.environ,
                "HOME": home,
                "OMEGA_MIND_MIRROR_PATH": mind_path,
                "OMEGA_OBSERVATIONS_PATH": obs_path,
            }
            r = subprocess.run(["node", harness_path], capture_output=True, text=True, timeout=30, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = json.loads(r.stdout)
            self.assertIn("MIND V1 marker", out["first"])
            self.assertIn("<observational_memory>", out["first"])
            self.assertIn("OBSERVATIONS tail marker", out["first"])
            self.assertIn("MIND V2 changed marker", out["second"])
            self.assertNotIn("MIND V1 marker", out["second"])
            self.assertTrue(out["sameMtimeIdentical"])
            self.assertIn("<observational_memory>", out["obs"])
        finally:
            shutil.rmtree(work, ignore_errors=True)


class TestPlanBuildPersistence(_TempPathsCase):
    def test_persists_only_outside_temp_dirs(self) -> None:
        root = os.path.join(self.dir, "shared_root")
        plan = BuildPlan(
            goal="autonomy wiring probe",
            target_files=["demo.py"],
            spec="probe",
            verify_cmd="true",
        )
        result = {"ok": True, "status": "DONE", "rounds": 1, "verify_rc": 0}
        saved = {k: os.environ.get(k) for k in ("OMEGA_SHARED_ROOT", "OMEGA_PERSIST_BUILD_RECORDS")}
        try:
            os.environ["OMEGA_SHARED_ROOT"] = root
            os.environ["OMEGA_PERSIST_BUILD_RECORDS"] = "1"
            # Temp cwd (unit-test hermeticity): nothing written.
            self.assertIsNone(_persist_build_trajectory(plan, result, cwd=self.dir))
            self.assertFalse(os.path.exists(os.path.join(root, "sandboxes")))
            # Real (non-temp) cwd: trajectory + observational line land under root.
            traj = _persist_build_trajectory(plan, result, cwd=REPO)
            self.assertIsNotNone(traj)
            assert traj is not None
            self.assertTrue(os.path.isfile(traj), traj)
            self.assertIn("build_", os.path.basename(traj))
            obs = os.path.join(root, "om", "OBSERVATIONS.md")
            self.assertTrue(os.path.isfile(obs))
            with open(obs, encoding="utf-8") as f:
                self.assertIn("omega build DONE", f.read())
        finally:
            for key, val in saved.items():
                if val is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = val


if __name__ == "__main__":
    unittest.main()
