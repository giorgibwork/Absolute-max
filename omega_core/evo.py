"""Evolution Laboratory: SIM + RRSI (#3) + ModularRSI (#4).

Implements governed recursive self-improvement strictly in an isolated
$TMPDIR/omega_lab workspace:
- ModularRSI: 5 distinct harness axes (agent_loop, tool_use, observation_mgmt,
  context_mgmt, completion_detect)
- RRSI: temporally annealed edit budget + pruner rejecting bloated or
  low-ROI patches before promotion
- SIM (Self-Improvement Memory): records rationale, predicted delta, observed
  delta, baseline vs candidate suite score, and decision
- PREPARE_ONLY: never overwrites live OS files; winning candidates emit a
  diff artifact + pending Approval Ticket for the human operator.
"""
from __future__ import annotations

import difflib
import hashlib
import math
import os
import shutil
import sqlite3
import time
import uuid
from collections.abc import Callable
from typing import Any

from . import (
    SCHEMA_BIT_EVO,
    OmegaPaths,
    ensure_dirs,
    get_paths,
    mark_schema_bit,
    schema_has_bit,
    tune_sqlite,
)
from .mission import MissionKernel

MODULAR_AXES = (
    "agent_loop",
    "tool_use",
    "observation_mgmt",
    "context_mgmt",
    "completion_detect",
)


def _connect(paths: OmegaPaths, *, read_only: bool = False) -> sqlite3.Connection:
    ensure_dirs(paths)
    conn = sqlite3.connect(paths.evolution_db, timeout=5.0)
    conn.row_factory = sqlite3.Row
    if schema_has_bit(conn, SCHEMA_BIT_EVO):
        tune_sqlite(conn, read_only=read_only)
        return conn
    tune_sqlite(conn, read_only=False)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sim_experiments (
            exp_id TEXT PRIMARY KEY,
            ts INTEGER NOT NULL,
            module TEXT NOT NULL,
            rationale TEXT NOT NULL,
            predicted_delta REAL NOT NULL,
            observed_delta REAL NOT NULL,
            round_num INTEGER NOT NULL,
            edit_budget_lines INTEGER NOT NULL,
            actual_edit_lines INTEGER NOT NULL,
            baseline_score REAL NOT NULL,
            candidate_score REAL NOT NULL,
            decision TEXT NOT NULL,
            reason TEXT NOT NULL,
            diff_path TEXT NOT NULL DEFAULT '',
            approval_id TEXT NOT NULL DEFAULT ''
        );
        """
    )
    mark_schema_bit(conn, SCHEMA_BIT_EVO)
    conn.commit()
    return conn


def annealed_edit_budget(round_num: int, base_budget: int = 80, decay: float = 0.85, floor: int = 10) -> int:
    """RRSI (#3): temporally annealed edit budget decays over rounds to fight overfitting."""
    return max(floor, int(round(base_budget * (decay ** max(0, int(round_num))))))


class EvolutionLab:
    def __init__(self, paths: OmegaPaths | None = None):
        self.paths = paths or get_paths()
        conn = _connect(self.paths)
        conn.close()

    def current_round(self, module: str) -> int:
        conn = _connect(self.paths)
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM sim_experiments WHERE module = ? AND decision IN ('PROPOSED','APPLIED')", (module,)
            ).fetchone()
            return int(row["c"])
        finally:
            conn.close()

    def run_candidate(
        self,
        *,
        module: str,
        target_file: str,
        candidate_content: str,
        rationale: str,
        predicted_delta: float,
        evaluator: Callable[[str], dict[str, Any]],
        baseline_score: float,
        base_budget: int = 80,
        min_roi_delta: float = 0.0,
    ) -> dict[str, Any]:
        """Evaluate a candidate file edit in an isolated sandbox copy (PREPARE_ONLY).

        The live target_file is NEVER modified. Its SHA-256 before and after is verified.
        """
        if module not in MODULAR_AXES:
            raise ValueError(f"Invalid ModularRSI axis '{module}'. Choose from {MODULAR_AXES}.")
        abs_target = os.path.abspath(os.path.expanduser(target_file))
        if not os.path.isfile(abs_target):
            raise FileNotFoundError(f"Target file not found: {abs_target}")

        with open(abs_target, "rb") as f:
            orig_bytes = f.read()
        orig_sha = hashlib.sha256(orig_bytes).hexdigest()
        orig_text = orig_bytes.decode("utf-8")

        exp_id = f"EVO-{int(time.time())}-{uuid.uuid4().hex[:6]}"
        round_n = self.current_round(module)
        budget = annealed_edit_budget(round_n, base_budget=base_budget)

        diff_lines = list(
            difflib.unified_diff(
                orig_text.splitlines(keepends=True),
                candidate_content.splitlines(keepends=True),
                fromfile=f"a/{os.path.basename(abs_target)}",
                tofile=f"b/{os.path.basename(abs_target)}",
            )
        )
        changed_lines = sum(
            1 for ln in diff_lines if (ln.startswith("+") or ln.startswith("-")) and not ln.startswith(("+++", "---"))
        )

        # RRSI Pre-Gate Pruner: reject bloated or zero-diff edits before running suite
        if changed_lines == 0:
            return self._record(
                exp_id, module, rationale, predicted_delta, 0.0, round_n, budget, 0,
                baseline_score, baseline_score, "REJECTED_PRUNED", "Zero-change candidate pruned.", "", ""
            )
        if changed_lines > budget:
            return self._record(
                exp_id, module, rationale, predicted_delta, 0.0, round_n, budget, changed_lines,
                baseline_score, baseline_score, "REJECTED_PRUNED",
                f"RRSI budget exceeded: {changed_lines} changed lines > round-{round_n} cap {budget}.", "", ""
            )

        # Isolated copy in $TMPDIR/omega_lab_<exp_id>
        lab_dir = os.path.join(self.paths.tmpdir, f"omega_lab_{exp_id}")
        os.makedirs(lab_dir, exist_ok=True)
        cand_path = os.path.join(lab_dir, os.path.basename(abs_target))
        diff_path = os.path.join(self.paths.omega_home, f"{exp_id}.patch")
        try:
            with open(cand_path, "w", encoding="utf-8") as f:
                f.write(candidate_content)
            eval_res = evaluator(cand_path)
            try:
                cand_score = float(eval_res.get("score", 0.0))
                if not math.isfinite(cand_score):
                    cand_score = 0.0
            except (TypeError, ValueError):
                cand_score = 0.0
            passed_all = bool(eval_res.get("passed_all", False))
            delta = round(cand_score - baseline_score, 4)

            # Verify live target untouched
            with open(abs_target, "rb") as f:
                after_sha = hashlib.sha256(f.read()).hexdigest()
            if after_sha != orig_sha:
                raise RuntimeError("ISOLATION BREACH: live file hash changed during lab run!")

            if not passed_all or delta < 0.0:
                return self._record(
                    exp_id, module, rationale, predicted_delta, delta, round_n, budget, changed_lines,
                    baseline_score, cand_score, "REJECTED_REGRESSION",
                    f"Non-regression gate failed (passed_all={passed_all}, delta={delta}).", "", ""
                )
            if delta < min_roi_delta:
                return self._record(
                    exp_id, module, rationale, predicted_delta, delta, round_n, budget, changed_lines,
                    baseline_score, cand_score, "REJECTED_PRUNED",
                    f"RRSI low-ROI prune: delta={delta} < min_roi={min_roi_delta}.", "", ""
                )

            with open(diff_path, "w", encoding="utf-8") as f:
                f.writelines(diff_lines)

            # Pre-promotion Goldfish zero-context diff gate (sees ONLY diff + test output)
            try:
                from omega_core.egm import goldfish_diff_review
                gf = goldfish_diff_review(
                    "".join(diff_lines),
                    f"baseline={baseline_score} candidate={cand_score} delta={delta:+.3f} changed_lines={changed_lines}",
                    use_llm=bool(os.environ.get("OMEGA_EVO_LLM_GOLDFISH")),
                )
                if gf.get("decision") in ("REVISE", "REDESIGN"):
                    flaws = "; ".join((gf.get("fatal_flaws") or gf.get("android_traps") or [gf.get("summary", "goldfish rejected")])[:3])
                    return self._record(
                        exp_id, module, rationale, predicted_delta, delta, round_n, budget, changed_lines,
                        baseline_score, cand_score, "REJECTED_GOLDFISH",
                        f"Goldfish diff gate blocked promotion: {flaws[:220]}", diff_path, ""
                    )
            except Exception as _exc:
                from omega_core.errors import swallow as _sw
                _sw("evo_goldfish", _exc)

            mk = MissionKernel(self.paths)
            apr = mk.request_approval(
                action_class="EVOLUTION_PROMOTE",
                summary=f"[{exp_id}] Promote {module} patch (+{delta:.3f}, {changed_lines} lines): {rationale[:120]}",
                command_or_payload=f"apply_patch:{diff_path} -> {abs_target}",
            )
            return self._record(
                exp_id, module, rationale, predicted_delta, delta, round_n, budget, changed_lines,
                baseline_score, cand_score, "PROPOSED",
                f"Qualified in isolated lab (+{delta:.3f}); PREPARE_ONLY patch awaits operator approval.",
                diff_path, apr["approval_id"]
            )
        finally:
            shutil.rmtree(lab_dir, ignore_errors=True)

    def _record(
        self,
        exp_id: str,
        module: str,
        rationale: str,
        predicted_delta: float,
        observed_delta: float,
        round_num: int,
        budget: int,
        actual_lines: int,
        baseline_score: float,
        candidate_score: float,
        decision: str,
        reason: str,
        diff_path: str,
        approval_id: str,
    ) -> dict[str, Any]:
        conn = _connect(self.paths)
        try:
            conn.execute(
                """
                INSERT INTO sim_experiments (
                    exp_id, ts, module, rationale, predicted_delta, observed_delta,
                    round_num, edit_budget_lines, actual_edit_lines,
                    baseline_score, candidate_score, decision, reason, diff_path, approval_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    exp_id, int(time.time()), module, rationale, predicted_delta, observed_delta,
                    round_num, budget, actual_lines, baseline_score, candidate_score,
                    decision, reason, diff_path, approval_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return {
            "exp_id": exp_id,
            "module": module,
            "round": round_num,
            "edit_budget_lines": budget,
            "actual_edit_lines": actual_lines,
            "baseline_score": baseline_score,
            "candidate_score": candidate_score,
            "observed_delta": observed_delta,
            "decision": decision,
            "reason": reason,
            "diff_path": diff_path,
            "approval_id": approval_id,
        }

    def list_experiments(self, limit: int = 20) -> list[dict[str, Any]]:
        conn = _connect(self.paths)
        try:
            rows = conn.execute(
                "SELECT * FROM sim_experiments ORDER BY ts DESC LIMIT ?", (max(1, min(100, int(limit))),)
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def folded_digests(self, limit: int = 20) -> list[str]:
        """Context Folding (arXiv:2611.28244): 1-line compact attempt catalog with lossless on-demand unfold."""
        exps = self.list_experiments(limit=limit)
        out: list[str] = []
        for e in exps:
            out.append(
                f"[{e['exp_id']}] {e['module']} | {e['decision']} | delta={e['observed_delta']:+.4f} "
                f"| lines={e['actual_edit_lines']}/{e['edit_budget_lines']} | {str(e['reason'])[:90]}"
            )
        return out

    def unfold_experiment(self, exp_id: str) -> dict[str, Any] | None:
        """Unfold a single folded experiment digest back to its full lossless record."""
        conn = _connect(self.paths)
        try:
            row = conn.execute("SELECT * FROM sim_experiments WHERE exp_id = ?", (exp_id.strip(),)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    # --- Darwin / Mendel Gödel Machine (DGM/MGM) Empirical Quality-Diversity Archive ---
    def _ensure_dgm_table(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS dgm_archive (
                variant_id TEXT PRIMARY KEY,
                ts INTEGER NOT NULL,
                axis TEXT NOT NULL,
                title TEXT NOT NULL,
                parent_a TEXT NOT NULL DEFAULT '',
                parent_b TEXT NOT NULL DEFAULT '',
                fitness REAL NOT NULL,
                latency_delta_ms REAL NOT NULL DEFAULT 0.0,
                cache_delta_pct REAL NOT NULL DEFAULT 0.0,
                evidence TEXT NOT NULL DEFAULT ''
            );
            """
        )

    def record_archive_variant(
        self,
        axis: str,
        title: str,
        *,
        fitness: float,
        latency_delta_ms: float = 0.0,
        cache_delta_pct: float = 0.0,
        parent_a: str = "",
        parent_b: str = "",
        evidence: str = "",
    ) -> dict[str, Any]:
        """Record an empirically verified harness variant into the DGM/MGM archive."""
        vid = f"DGM-{uuid.uuid4().hex[:8]}"
        ax = axis if axis in MODULAR_AXES else "tool_use"
        conn = _connect(self.paths)
        try:
            self._ensure_dgm_table(conn)
            conn.execute(
                """
                INSERT INTO dgm_archive (
                    variant_id, ts, axis, title, parent_a, parent_b,
                    fitness, latency_delta_ms, cache_delta_pct, evidence
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (vid, int(time.time()), ax, title[:180], parent_a, parent_b, float(fitness), float(latency_delta_ms), float(cache_delta_pct), evidence[:500]),
            )
            conn.commit()
        finally:
            conn.close()
        return {"variant_id": vid, "axis": ax, "title": title, "fitness": float(fitness)}

    def sample_hybrid_parents(self) -> list[dict[str, Any]]:
        """Mendel Gödel Machine cross-lineage selection: pick the highest-fitness champion per distinct axis."""
        conn = _connect(self.paths)
        try:
            self._ensure_dgm_table(conn)
            rows = conn.execute(
                """
                SELECT a.* FROM dgm_archive a
                INNER JOIN (SELECT axis, MAX(fitness) AS max_f FROM dgm_archive GROUP BY axis) b
                ON a.axis = b.axis AND a.fitness = b.max_f
                ORDER BY a.fitness DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def dgm_summary(self) -> dict[str, Any]:
        conn = _connect(self.paths)
        try:
            self._ensure_dgm_table(conn)
            total = conn.execute("SELECT COUNT(*) FROM dgm_archive").fetchone()[0]
            champions = self.sample_hybrid_parents()
            return {
                "total_variants": int(total),
                "axes_covered": sorted({c["axis"] for c in champions}),
                "champions": champions[:5],
            }
        finally:
            conn.close()
