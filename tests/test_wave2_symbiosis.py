from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_EXO = os.path.join(_ROOT, "exocortex")
for _path in (_EXO, _ROOT):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import mission_queue  # noqa: E402
import orchestrator  # noqa: E402
import routing  # noqa: E402
from omega_core import get_paths  # noqa: E402
from omega_core.goal_drive import check, set_drive  # noqa: E402
from omega_core.harness import route_model  # noqa: E402
from omega_core.organism import priors_for, record_subsystem_outcome  # noqa: E402
from omega_core.plan_build_loop import BuildPlan, execute_plan_build_loop  # noqa: E402
from omega_core.research import ResearchEngine  # noqa: E402
from scripts import moss_evolve  # noqa: E402


class TestWave2Symbiosis(unittest.TestCase):
    def test_goal_drive_reorders_known_failures_and_records_results(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(omega_home=td)
            set_drive("objective", "true", extra_checks=["false"], paths=paths)
            first = check(paths, force=True)
            self.assertFalse(first["met"])
            priors = priors_for("goal_drive", ["true", "false"], question="objective", paths=paths)
            self.assertGreater(priors["true"]["utility"], priors["false"]["utility"])
            second = check(paths, force=True)
            self.assertEqual(second["checks"][0]["cmd"], "false")
            self.assertEqual(second["checks"][1]["cmd"], "true")

    def test_planner_and_harness_use_scoped_priors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(omega_home=td)
            work = Path(td) / "work"
            work.mkdir()
            plan = BuildPlan(
                goal="write demo.py",
                target_files=["demo.py"],
                spec="Create demo.py",
                verify_cmd='python3 -c "print(1)"',
                coders=("coder-b", "coder-a"),
            )
            record_subsystem_outcome(
                "plan_build_loop", "coder-b", "failure", question=plan.goal,
                scope=str(work), paths=paths,
            )
            record_subsystem_outcome(
                "plan_build_loop", "coder-a", "win", question=plan.goal,
                scope=str(work), paths=paths,
            )

            def coder_fn(spec: str, model: str) -> dict:
                (work / "demo.py").write_text("VALUE = 42\n", encoding="utf-8")
                return {"ok": True, "model": model}

            result = execute_plan_build_loop(
                plan, cwd=str(work), coder_fn=coder_fn,
                verify_fn=lambda cmd, timeout: (0, "ok"), organism_paths=paths,
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["coder_used"], "coder-a")

            record_subsystem_outcome("harness", "local_omega_llm", "failure", question="goal", paths=paths)
            record_subsystem_outcome("harness", "openrouter/free", "win", question="goal", paths=paths)
            routed = route_model("local_omega_llm", "goal", paths=paths)
            self.assertEqual(routed["model"], "openrouter/free")

    def test_offline_research_reranks_sources_from_real_priors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(omega_home=td)
            question = "SQLite WAL consistency"
            bad = "https://bad.example/page"
            good = "https://good.example/page"
            for _ in range(2):
                record_subsystem_outcome("research", bad, "failure", question=question, paths=paths)
            record_subsystem_outcome("research", good, "win", question=question, paths=paths)
            with mock.patch.dict(os.environ, {"HOME": td}):
                result = ResearchEngine(paths=paths).run(
                    question, urls=[bad, good], offline=True, live_search=False, web_ground=False,
                )
            self.assertEqual(result["organism_source_order"][0], good)
            self.assertEqual(result["organism_source_order"][1], bad)

    def test_exocortex_real_failure_changes_next_routing_choice(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths = get_paths(omega_home=str(root / "omega"))
            config_path = root / "exocortex.json"
            config_path.write_text(json.dumps({
                "stages": {"gather": ["model-b", "model-a"]},
                "sparing_daily_caps": {},
                "decree_cmd": "true",
                "gather_cmd": "true",
                "build_cmd": "true",
                "verify_cmd": "false",
            }), encoding="utf-8")
            queue_path = root / "missions.json"
            action_path = root / "ACTION_QUEUE.md"
            checkpoint_path = root / "checkpoints.json"
            with (
                mock.patch.object(routing, "CONFIG", str(config_path)),
                mock.patch.object(routing, "SPEND", str(root / "spend.json")),
                mock.patch.object(mission_queue, "QUEUE", str(queue_path)),
                mock.patch.object(mission_queue, "ACTION_MD", str(action_path)),
                mock.patch.object(orchestrator, "CONFIG", str(config_path)),
                mock.patch.object(orchestrator, "CHECKPOINT", str(checkpoint_path)),
            ):
                before = routing.pick("gather", paths=paths)
                self.assertEqual(before["engine"], "model-b")
                mission = mission_queue.add("real failing mission", tier=0, engine="model-b")
                status = orchestrator.process(
                    mission, orchestrator.load_config(), log=lambda *_: None,
                    organism_paths=paths,
                )
                self.assertEqual(status, "escalated")
                after = routing.pick("gather", paths=paths)
                self.assertEqual(after["engine"], "model-a")
                prior = priors_for("exocortex", ["model-b"], paths=paths)["model-b"]
                self.assertGreaterEqual(prior["failures"], 2)

    def test_moss_refuses_dirty_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            (repo / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
            with mock.patch.object(moss_evolve, "WORKSPACE", repo):
                result = moss_evolve.run_cycle("explicit goal")
            self.assertFalse(result["ok"])
            self.assertEqual(result["stage"], "preflight")
            self.assertEqual(result["reason"], "worktree_not_clean")

    def test_moss_selects_real_hotspot_and_stages_only_named_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = get_paths(omega_home=td)
            empty_goal, empty_hotspot = moss_evolve._resolve_goal(None, paths)
            self.assertEqual(empty_goal, "")
            self.assertIsNone(empty_hotspot)
            record_subsystem_outcome(
                "research", "https://bad.example/page", "failure",
                question="source failure", paths=paths,
            )
            goal, hotspot = moss_evolve._resolve_goal(None, paths)
            self.assertIsNotNone(hotspot)
            self.assertIn("research.py", goal)
            self.assertIn("failure hotspot", goal)

            repo = Path(td) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            (repo / "one.txt").write_text("one\n", encoding="utf-8")
            (repo / "two.txt").write_text("two\n", encoding="utf-8")
            subprocess.run(["git", "add", "one.txt", "two.txt"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
            (repo / "one.txt").write_text("one changed\n", encoding="utf-8")
            (repo / "two.txt").write_text("two changed\n", encoding="utf-8")
            self.assertTrue(moss_evolve._stage_changed_paths(["one.txt"], cwd=repo))
            staged = subprocess.run(
                ["git", "diff", "--cached", "--name-only"], cwd=repo,
                check=True, capture_output=True, text=True,
            ).stdout.splitlines()
            self.assertEqual(staged, ["one.txt"])


if __name__ == "__main__":
    unittest.main()
