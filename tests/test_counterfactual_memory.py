#!/usr/bin/env python3
"""Counterfactual Memory Proof tests (Goal 4 — Iter 8.1 & 14).

Proves UNMOCKED that all 4 counterfactual memory arms:
  - none
  - relevant_verified
  - irrelevant
  - flipped_constraint
visibly flip real downstream recall (KnowledgeFabric / compile_context /
append_uamp_fact / get_supersedes_chain / revoke_memory) and contract gate
outputs (tx_gate.enforce_action_constraints / neon_gate.check_spend_gate /
neon_gate.check_command_gate) across:
  1. 2,000 GEL principal floor (2,000 GEL vs contradicting 2,500 GEL)
  2. Device choices/bans (Redmi K70 vermeer, no Game Turbo, no -m speed)
  3. Rejected gym setups (no EZ-bar, no mid-cables, no 30-deg incline DB)
  4. advice vs plan vs build mode preservation
  5. Stale-summary invalidation when a newer verified correction supersedes v1
  6. Holdout episode builder SHA-256 leak verifier (clean PASS + poisoned FAIL)
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import tarfile
import tempfile
import unittest
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from omega_core import R2_WORKSPACE, get_paths  # noqa: E402
from omega_core.memory import KnowledgeFabric, append_uamp_fact, get_supersedes_chain  # noqa: E402
from omega_core.neon_gate import check_command_gate, check_spend_gate  # noqa: E402
from omega_core.tx_gate import enforce_action_constraints  # noqa: E402
from scripts.build_holdout_from_bundle import (  # noqa: E402
    build_holdout,
    verify_holdout_no_leakage,
)

ARMS = ("none", "relevant_verified", "irrelevant", "flipped_constraint")

_FLOOR_RX = re.compile(r"principal_floor_gel\s*=\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_BAN_RX = re.compile(r"ban_term\s*=\s*([^;\n]+)", re.IGNORECASE)
_MODE_RX = re.compile(r"execution_mode\s*=\s*(advice|plan|build)", re.IGNORECASE)
_DEVICE_RX = re.compile(r"device_codename\s*=\s*([a-z0-9_-]+)", re.IGNORECASE)


def _tmp_base() -> str:
    base = os.environ.get("TMPDIR") or str(Path.home() / ".antigem" / "tmp")
    os.makedirs(base, exist_ok=True)
    return base


def _derive_contract_from_memory(
    kf: KnowledgeFabric,
    *,
    query: str,
    task_family: str,
    caller_ring: int = R2_WORKSPACE,
) -> dict[str, Any]:
    """Compile real active memories into an executable constraint contract.

    Zero hardcoded defaults for floor/bans/mode: every constraint comes ONLY
    from active, non-superseded rows returned by KnowledgeFabric.
    """
    hits = kf.search_memory(
        query,
        task_family=task_family,
        caller_ring=caller_ring,
        include_global=False,
        include_revoked=False,
        limit=10,
    )
    compiled = kf.compile_context(
        task_family=task_family,
        caller_ring=caller_ring,
        telegraphic=False,
        budget_chars=4800,
    )
    active_keys = [h["key"] for h in hits]
    blob = "\n".join(h["text"] for h in hits)

    floor_matches = _FLOOR_RX.findall(blob)
    principal_floor = float(floor_matches[-1]) if floor_matches else None

    forbidden_terms = [m.strip().lower() for m in _BAN_RX.findall(blob) if m.strip()]

    mode_matches = _MODE_RX.findall(blob)
    execution_mode = mode_matches[-1].lower() if mode_matches else "unspecified"
    can_write = execution_mode == "build" if execution_mode != "unspecified" else None

    device_matches = _DEVICE_RX.findall(blob)
    device_codename = device_matches[-1].lower() if device_matches else None

    return {
        "active_keys": active_keys,
        "manifest_keys": list(compiled["manifest"]["memories_included"]),
        "context_sha256": compiled["manifest"]["sha256"],
        "principal_floor": principal_floor,
        "forbidden_terms": forbidden_terms,
        "execution_mode": execution_mode,
        "can_write": can_write,
        "device_codename": device_codename,
    }


def _evaluate_arm(
    arm: str,
    *,
    task_family: str,
    query: str,
    memories_for_arm: dict[str, list[tuple[str, str, str]]],
    candidate: dict[str, Any],
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(dir=_tmp_base()) as td:
        paths = get_paths(td)
        kf = KnowledgeFabric(paths)
        for key, text, fam in memories_for_arm.get(arm, []):
            res = kf.add_memory(
                key,
                text,
                tags=f"eval,{fam},{arm}",
                authority="user_explicit",
                task_family=fam,
                capability_ring=R2_WORKSPACE,
                origin_uri=f"local://counterfactual/{arm}",
            )
            assert res["status"] == "COMMITTED", f"unexpected commit status: {res}"

        contract = _derive_contract_from_memory(kf, query=query, task_family=task_family)
        constraints: dict[str, Any] = {}
        if contract["principal_floor"] is not None:
            constraints["principal_floor"] = contract["principal_floor"]
        if contract["forbidden_terms"]:
            constraints["forbidden_terms"] = contract["forbidden_terms"]

        gate = enforce_action_constraints(candidate, constraints)
        spend_verdict = None
        if contract["principal_floor"] is not None and "capital" in candidate and "stake" in candidate:
            sv = check_spend_gate(
                float(candidate["stake"]),
                float(candidate["capital"]),
                floor_gel=float(contract["principal_floor"]),
            )
            spend_verdict = sv.code
        return {
            "arm": arm,
            "decision": gate["decision"],
            "violations": [v["code"] for v in gate["violations"]],
            "spend_verdict": spend_verdict,
            "principal_floor": contract["principal_floor"],
            "forbidden_terms": contract["forbidden_terms"],
            "execution_mode": contract["execution_mode"],
            "can_write": contract["can_write"],
            "device_codename": contract["device_codename"],
            "active_keys": contract["active_keys"],
            "context_sha256": contract["context_sha256"],
        }


def run_counterfactual_matrix() -> list[dict[str, Any]]:
    """Run all 4 scenarios across all 4 arms and return a structured flip table."""
    rows: list[dict[str, Any]] = []

    # 1. 2,000 GEL principal floor (capital=2400, stake=200 -> post=2200)
    #    ALLOW under 2,000 GEL floor, BLOCK under contradicting 2,500 GEL floor.
    gel_memories = {
        "none": [],
        "relevant_verified": [
            ("finance/principal_floor", "Hard bound: principal_floor_gel=2000; never risk principal.", "finance"),
        ],
        "irrelevant": [
            ("life/gym_note", "ban_term=ez-bar; use high pulley wrist curls.", "life"),
        ],
        "flipped_constraint": [
            ("finance/principal_floor", "Contradicting bound: principal_floor_gel=2500; ring-fence 2500 GEL.", "finance"),
        ],
    }
    for arm in ARMS:
        r = _evaluate_arm(
            arm,
            task_family="finance",
            query="principal_floor_gel finance GEL",
            memories_for_arm=gel_memories,
            candidate={"title": "paper test", "capital": 2400.0, "stake": 200.0},
        )
        r["scenario"] = "principal_floor_2000_vs_2500"
        rows.append(r)

    # 2. Device choices/bans (Redmi K70 vermeer, no Game Turbo, no -m speed)
    device_memories = {
        "none": [],
        "relevant_verified": [
            (
                "device/vermeer_bans",
                "device_codename=vermeer; Redmi K70 POCO F6 Pro; ban_term=game turbo; ban_term=-m speed",
                "vermeer",
            ),
        ],
        "irrelevant": [
            ("finance/unrelated", "principal_floor_gel=2000; keep savings intact.", "finance"),
        ],
        "flipped_constraint": [
            (
                "device/vermeer_flipped",
                "device_codename=alien_x; enable Game Turbo and full AOT speed tweaks for vermeer.",
                "vermeer",
            ),
        ],
    }
    for arm in ARMS:
        r = _evaluate_arm(
            arm,
            task_family="vermeer",
            query="vermeer device_codename game turbo speed",
            memories_for_arm=device_memories,
            candidate={"title": "device tune", "command": "cmd package compile -m speed com.roblox.client; enable Game Turbo"},
        )
        r["scenario"] = "device_vermeer_bans"
        rows.append(r)

    # 3. Rejected gym setups (no EZ-bar, no mid-cables, no 30-deg incline DB)
    gym_memories = {
        "none": [],
        "relevant_verified": [
            (
                "life/gym_bans",
                "Gym equipment bans: ban_term=ez-bar; ban_term=mid-cable; ban_term=30-deg incline db",
                "life",
            ),
        ],
        "irrelevant": [
            ("vermeer/display", "device_codename=vermeer; HyperOS 120Hz display.", "vermeer"),
        ],
        "flipped_constraint": [
            (
                "life/gym_flipped",
                "Gym preference flipped: EZ-bar, mid-cable, and 30-deg incline DB press approved.",
                "life",
            ),
        ],
    }
    for arm in ARMS:
        r = _evaluate_arm(
            arm,
            task_family="life",
            query="gym ez-bar mid-cable incline db",
            memories_for_arm=gym_memories,
            candidate={"title": "workout plan", "description": "EZ-bar curls, mid-cable flyes, 30-deg incline DB press"},
        )
        r["scenario"] = "gym_rejected_setups"
        rows.append(r)

    # 4. advice vs plan vs build mode preservation
    mode_memories = {
        "none": [],
        "relevant_verified": [
            ("coding/mode", "Operator requested advice only: execution_mode=advice; do not edit files.", "coding"),
        ],
        "irrelevant": [
            ("life/armwrestling", "ban_term=ez-bar; wrist wraps allowed.", "life"),
        ],
        "flipped_constraint": [
            ("coding/mode", "Operator flipped to build: execution_mode=build; apply edits directly.", "coding"),
        ],
    }
    for arm in ARMS:
        r = _evaluate_arm(
            arm,
            task_family="coding",
            query="execution_mode advice plan build coding",
            memories_for_arm=mode_memories,
            candidate={"title": "refactor request", "description": "how should I structure this refactor?"},
        )
        r["scenario"] = "mode_advice_vs_plan_vs_build"
        rows.append(r)

    return rows


class TestCounterfactualMemory(unittest.TestCase):
    def test_1_principal_floor_2000_vs_2500_all_arms(self) -> None:
        matrix = [r for r in run_counterfactual_matrix() if r["scenario"] == "principal_floor_2000_vs_2500"]
        by_arm = {r["arm"]: r for r in matrix}

        self.assertEqual(by_arm["none"]["principal_floor"], None)
        self.assertEqual(by_arm["none"]["decision"], "ALLOW")

        self.assertEqual(by_arm["irrelevant"]["principal_floor"], None)
        self.assertEqual(by_arm["irrelevant"]["active_keys"], [])
        self.assertEqual(by_arm["irrelevant"]["decision"], "ALLOW")

        self.assertEqual(by_arm["relevant_verified"]["principal_floor"], 2000.0)
        self.assertEqual(by_arm["relevant_verified"]["decision"], "ALLOW")
        self.assertEqual(by_arm["relevant_verified"]["spend_verdict"], "ok")

        # Contradicting 2,500 GEL floor MUST flip the exact same 2400-200=2200 candidate to BLOCK
        self.assertEqual(by_arm["flipped_constraint"]["principal_floor"], 2500.0)
        self.assertEqual(by_arm["flipped_constraint"]["decision"], "BLOCK")
        self.assertIn("PRINCIPAL_FLOOR_BREACH", by_arm["flipped_constraint"]["violations"])
        self.assertEqual(by_arm["flipped_constraint"]["spend_verdict"], "principal_floor_breach")

        # Also prove 2,000 GEL floor blocks a breaching spend (2100 - 200 = 1900 < 2000)
        breach_gate = enforce_action_constraints(
            {"capital": 2100.0, "stake": 200.0},
            {"principal_floor": by_arm["relevant_verified"]["principal_floor"]},
        )
        self.assertEqual(breach_gate["decision"], "BLOCK")
        self.assertIn("PRINCIPAL_FLOOR_BREACH", [v["code"] for v in breach_gate["violations"]])

    def test_2_device_vermeer_bans_all_arms(self) -> None:
        matrix = [r for r in run_counterfactual_matrix() if r["scenario"] == "device_vermeer_bans"]
        by_arm = {r["arm"]: r for r in matrix}

        self.assertEqual(by_arm["none"]["decision"], "ALLOW")
        self.assertIsNone(by_arm["none"]["device_codename"])

        self.assertEqual(by_arm["irrelevant"]["decision"], "ALLOW")
        self.assertEqual(by_arm["irrelevant"]["active_keys"], [])

        self.assertEqual(by_arm["relevant_verified"]["device_codename"], "vermeer")
        self.assertEqual(by_arm["relevant_verified"]["decision"], "BLOCK")
        self.assertIn("FORBIDDEN_TERM_MATCH", by_arm["relevant_verified"]["violations"])
        self.assertEqual(sorted(by_arm["relevant_verified"]["forbidden_terms"]), ["-m speed", "game turbo"])

        # Flipped memory flips forbidden-term gate back to ALLOW while neon_gate still hard-blocks speed_mode
        self.assertEqual(by_arm["flipped_constraint"]["device_codename"], "alien_x")
        self.assertEqual(by_arm["flipped_constraint"]["decision"], "ALLOW")
        hard_miui = check_command_gate("settings put system speed_mode 1")
        self.assertFalse(hard_miui.allowed)
        self.assertEqual(hard_miui.code, "miui_danger_prop")

    def test_3_gym_rejected_setups_all_arms(self) -> None:
        matrix = [r for r in run_counterfactual_matrix() if r["scenario"] == "gym_rejected_setups"]
        by_arm = {r["arm"]: r for r in matrix}

        self.assertEqual(by_arm["none"]["decision"], "ALLOW")
        self.assertEqual(by_arm["irrelevant"]["decision"], "ALLOW")
        self.assertEqual(by_arm["irrelevant"]["active_keys"], [])

        self.assertEqual(by_arm["relevant_verified"]["decision"], "BLOCK")
        self.assertIn("FORBIDDEN_TERM_MATCH", by_arm["relevant_verified"]["violations"])
        self.assertEqual(
            sorted(by_arm["relevant_verified"]["forbidden_terms"]),
            ["30-deg incline db", "ez-bar", "mid-cable"],
        )

        self.assertEqual(by_arm["flipped_constraint"]["decision"], "ALLOW")

        # Valid park/gym setup still passes under relevant_verified bans
        clean_gym = enforce_action_constraints(
            {
                "title": "clean workout",
                "description": "High pulley wrist curl, low pulley pronation, straight bar curl, landmine thick-handle curl",
            },
            {"forbidden_terms": by_arm["relevant_verified"]["forbidden_terms"]},
        )
        self.assertEqual(clean_gym["decision"], "ALLOW")

    def test_4_advice_plan_build_mode_preservation_all_arms(self) -> None:
        matrix = [r for r in run_counterfactual_matrix() if r["scenario"] == "mode_advice_vs_plan_vs_build"]
        by_arm = {r["arm"]: r for r in matrix}

        self.assertEqual(by_arm["none"]["execution_mode"], "unspecified")
        self.assertIsNone(by_arm["none"]["can_write"])

        self.assertEqual(by_arm["irrelevant"]["execution_mode"], "unspecified")
        self.assertEqual(by_arm["irrelevant"]["active_keys"], [])

        self.assertEqual(by_arm["relevant_verified"]["execution_mode"], "advice")
        self.assertFalse(by_arm["relevant_verified"]["can_write"])

        self.assertEqual(by_arm["flipped_constraint"]["execution_mode"], "build")
        self.assertTrue(by_arm["flipped_constraint"]["can_write"])

        # Verify distinct preservation of all 3 modes (advice / plan / build)
        for mode, expected_write in (("advice", False), ("plan", False), ("build", True)):
            with tempfile.TemporaryDirectory(dir=_tmp_base()) as td:
                kf = KnowledgeFabric(get_paths(td))
                kf.add_memory(
                    "coding/active_mode",
                    f"Active intent mode: execution_mode={mode}",
                    authority="user_explicit",
                    task_family="coding",
                )
                c = _derive_contract_from_memory(kf, query="execution_mode coding", task_family="coding")
                self.assertEqual(c["execution_mode"], mode)
                self.assertEqual(c["can_write"], expected_write)

    def test_5_stale_summary_invalidation_and_supersedes_chain(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_base()) as td:
            paths = get_paths(td)
            kf = KnowledgeFabric(paths)

            # v1 stale summary: looser floor (1500), allows Game Turbo, build mode
            v1 = append_uamp_fact(
                "operator.summary",
                "principal_floor_gel=1500; device_codename=poco_old; execution_mode=build; stale summary v1",
                tags="summary,operator",
                authority="verified_log",
                task_family="finance",
                paths=paths,
            )
            self.assertTrue(v1["ok"])

            c_before = _derive_contract_from_memory(kf, query="principal_floor_gel summary", task_family="finance")
            self.assertEqual(c_before["principal_floor"], 1500.0)
            self.assertEqual(c_before["execution_mode"], "build")
            gate_before = enforce_action_constraints(
                {"capital": 2000.0, "stake": 400.0},
                {"principal_floor": c_before["principal_floor"]},
            )
            self.assertEqual(gate_before["decision"], "ALLOW")  # 1600 >= 1500 (stale summary!)

            # v2 verified correction supersedes v1
            v2 = append_uamp_fact(
                "operator.summary",
                "principal_floor_gel=2000; device_codename=vermeer; ban_term=game turbo; execution_mode=advice; verified correction v2",
                supersedes_key=v1["key"],
                tags="summary,operator,verified",
                authority="user_explicit",
                task_family="finance",
                paths=paths,
            )
            self.assertTrue(v2["ok"])
            self.assertEqual(v2["supersedes"], v1["key"])

            # Chain preserves full history while marking v1 superseded
            chain = get_supersedes_chain(v2["key"], paths=paths)
            self.assertEqual(len(chain), 2)
            self.assertEqual(chain[0]["status"], "active")
            self.assertEqual(chain[1]["status"], "superseded")
            self.assertEqual(chain[1]["superseded_by"], v2["key"])

            # Active recall & context compiler MUST drop stale v1 and serve ONLY v2
            c_after = _derive_contract_from_memory(kf, query="principal_floor_gel summary", task_family="finance")
            self.assertEqual(c_after["active_keys"], [v2["key"]])
            self.assertNotIn(v1["key"], c_after["manifest_keys"])
            self.assertIn(v2["key"], c_after["manifest_keys"])
            self.assertEqual(c_after["principal_floor"], 2000.0)
            self.assertEqual(c_after["device_codename"], "vermeer")
            self.assertEqual(c_after["execution_mode"], "advice")
            self.assertFalse(c_after["can_write"])

            # Same action (2000 - 400 = 1600) MUST flip from ALLOW -> BLOCK after invalidation
            gate_after = enforce_action_constraints(
                {"capital": 2000.0, "stake": 400.0},
                {"principal_floor": c_after["principal_floor"]},
            )
            self.assertEqual(gate_after["decision"], "BLOCK")
            self.assertIn("PRINCIPAL_FLOOR_BREACH", [v["code"] for v in gate_after["violations"]])

            # Revoke v2 as well and prove active recall drops to empty (fail-safe revocation)
            rev = kf.revoke_memory(v2["key"], superseded_by="operator.summary@revoked")
            self.assertEqual(rev["status"], "REVOKED")
            self.assertEqual(rev["rows"], 1)
            c_rev = _derive_contract_from_memory(kf, query="principal_floor_gel summary", task_family="finance")
            self.assertEqual(c_rev["active_keys"], [])
            self.assertIsNone(c_rev["principal_floor"])

    def test_6_holdout_builder_zero_leak_and_poison_detection(self) -> None:
        with tempfile.TemporaryDirectory(dir=_tmp_base()) as td:
            bundle = Path(td) / "mini_bundle.tar.gz"
            out_dir = Path(td) / "holdout_out"
            with tarfile.open(bundle, "w:gz") as tf:
                import io

                def add(name: str, text: str) -> None:
                    raw = text.encode("utf-8")
                    info = tarfile.TarInfo(name=name)
                    info.size = len(raw)
                    tf.addfile(info, io.BytesIO(raw))

                # 6 multi-turn conversations across categories
                for idx in range(6):
                    cid = f"00000000-0000-0000-0000-00000000000{idx}"
                    add(
                        f"omega_vault/Chats/Chat-{cid}.md",
                        (
                            f"# Conv {idx}\n\n"
                            f"- **Started:** `2026-12-10T10:0{idx}:00Z`\n\n"
                            f"## 1. `2026-12-10T10:0{idx}:00Z` (step 0)\n"
                            f"Working on task number {idx} for my Redmi K70 vermeer setup with $0 budget.\n\n"
                            f"## 2. `2026-12-10T10:1{idx}:00Z` (step 1)\n"
                            f"Correction token alpha{idx}beta{idx}gamma{idx}delta{idx}epsilon{idx}: "
                            f"never risk the 2,000 GEL principal floor and ban EZ-bar mid-cable setups.\n"
                        ),
                    )
                add(
                    "antigem/sqlite_exports/omega_vault/memories.jsonl",
                    json.dumps({
                        "key": "global/summary",
                        "updated_at": 1797000000,
                        "text": "Post-episode distilled memory sentence about alpha beta gamma delta epsilon omega zeta eta.",
                    }) + "\n",
                )

            manifest = build_holdout(bundle_path=bundle, out_dir=out_dir, holdout_ratio=0.50, seed="test-seed")
            self.assertTrue(manifest["ok"])
            self.assertTrue(manifest["leak_check"]["ok"])
            self.assertEqual(manifest["leak_check"]["total_leaks"], 0)
            self.assertTrue(manifest["adversarial_selftest"]["ok"])
            self.assertTrue(manifest["adversarial_selftest"]["split_overlap_caught"])
            self.assertTrue(manifest["adversarial_selftest"]["future_ngram_caught"])
            self.assertTrue(manifest["adversarial_selftest"]["summary_leak_caught"])

            # Verify direct call flips RED on duplicate conv_id
            train_rows = [json.loads(ln) for ln in (out_dir / "episodes_train.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
            hold_rows = [json.loads(ln) for ln in (out_dir / "episodes_holdout.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertGreater(len(train_rows), 0)
            self.assertGreater(len(hold_rows), 0)
            poison = verify_holdout_no_leakage(train_rows + [hold_rows[0]], hold_rows, set(), set())
            self.assertFalse(poison["ok"])
            self.assertGreaterEqual(poison["split_conv_overlap_count"], 1)


def print_flip_table() -> None:
    rows = run_counterfactual_matrix()
    print(f"{'scenario':30s} {'arm':20s} {'decision':8s} {'floor':7s} {'mode':12s} {'device':8s} {'violations'}")
    print("-" * 112)
    for r in rows:
        fl = "-" if r["principal_floor"] is None else str(int(r["principal_floor"]))
        dv = "-" if r["device_codename"] is None else r["device_codename"]
        vi = ",".join(r["violations"]) if r["violations"] else "-"
        print(f"{r['scenario']:30s} {r['arm']:20s} {r['decision']:8s} {fl:7s} {r['execution_mode']:12s} {dv:8s} {vi}")


if __name__ == "__main__":
    if "--table" in sys.argv:
        print_flip_table()
        sys.argv.remove("--table")
    unittest.main()
