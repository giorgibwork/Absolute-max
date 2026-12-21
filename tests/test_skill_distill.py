"""Unmocked tests for omega_core.skill_distill (post-session experience distillation)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from omega_core.skill_distill import (
    VALID_RULE_KINDS,
    _parse_rules_json,
    _sample_markdown_chunks,
    distill_experience,
    distill_markdown_file,
    get_prompt_rules,
)


class TestSkillDistill(unittest.TestCase):
    def test_distill_dedup_and_anti_bloat_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cdir = root / "candidates"
            rdir = root / "ralph"
            db_p = root / "skills.json"
            obs_p = root / "index.md"
            err_p = root / "errors.jsonl"

            # Create fake outer-loop rejected + accepted runs
            for rid, dec, reason in [
                ("run_001", "REJECTED", "held_out_regression"),
                ("run_002", "ACCEPTED", "improved:90->95"),
            ]:
                rd = cdir / rid
                rd.mkdir(parents=True)
                (rd / "manifest.json").write_text(json.dumps({
                    "run_id": rid,
                    "decision": dec,
                    "reason": reason,
                    "hypothesis": "test_hyp",
                    "safety": {"touched_files": ["omega_core/router.py"]},
                }))
                (rd / "score.json").write_text(json.dumps({"fitness": 95.0, "weaknesses": [reason]}))

            # Create fake ralph stuck loop
            jd = rdir / "job1"
            jd.mkdir(parents=True)
            (jd / "state.json").write_text(json.dumps({
                "job_id": "job1",
                "status": "STUCK_LOOP",
                "reason": "identical_state_x3",
                "iter": 3,
            }))

            res1 = distill_experience(
                candidates_dir=cdir,
                ralph_dir=rdir,
                errors_path=err_p,
                db_path=db_p,
                obsidian_path=obs_p,
                max_rules=2,
            )
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["total_active_rules"], 2)  # hard anti-bloat cap enforced
            self.assertEqual(res1["rules_pruned"], 1)
            self.assertTrue(obs_p.exists())

            # Second pass on same sources must NOT duplicate or inflate
            res2 = distill_experience(
                candidates_dir=cdir,
                ralph_dir=rdir,
                errors_path=err_p,
                db_path=db_p,
                obsidian_path=obs_p,
                max_rules=2,
            )
            self.assertEqual(res2["new_rules_added"], 0)
            self.assertEqual(len(get_prompt_rules(limit=5, db_path=db_p)), 2)



    def test_distill_markdown_file_offline(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            md = root / "chat.md"
            md.write_text(
                "# Chat Log\n"
                "- Never run --self-update under Android glibc wrapper because it overwrites ld-linux-aarch64.so.1.\n"
                "- Always place --replace before the job name in omega-bg start commands.\n",
                encoding="utf-8",
            )
            res = distill_markdown_file(
                md,
                db_path=root / "skills.json",
                obsidian_path=root / "idx.md",
                use_llm=False,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["new_rules_added"], 2)


    def test_parse_multi_json_and_full_file_sampling(self) -> None:
        raw = (
            '{"rules": [{"kind": "WINNING_PATTERN", "trigger": "k1", "rule": "Rule one from first JSON object."}]}\n'
            '{"rules": [{"kind": "ANTI_PATTERN", "trigger": "k2", "rule": "Rule two from second JSON object."}]}'
        )
        parsed = _parse_rules_json(raw)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["trigger"], "k1")
        self.assertEqual(parsed[1]["trigger"], "k2")
        self.assertIn("THINKING_MODEL", VALID_RULE_KINDS)
        self.assertIn("REASONING_PRINCIPLE", VALID_RULE_KINDS)
        self.assertIn("ARCHITECTURE_PRINCIPLE", VALID_RULE_KINDS)

        big = ("START_" + "a" * 50000 + "_MID_" + "b" * 50000 + "_END")
        chunks = _sample_markdown_chunks(big, chunk_size=1000, max_chunks=6)
        self.assertEqual(len(chunks), 6)
        self.assertTrue(chunks[0].startswith("START_"))
        self.assertTrue(chunks[-1].endswith("_END"))


if __name__ == "__main__":
    unittest.main()
