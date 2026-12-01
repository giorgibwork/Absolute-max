"""FGSE — Falsification-Gated Self-Evolution (arXiv:2611.14326).

Gate for memory/RSI admission: every candidate lesson is a hypothesis h with
precondition, behavior change, expected effect, and verifier.

Gate (temporary state only):
1. Target-transfer T(h): similar pattern, different instance. Require gain >= eta
2. Falsification F(h): boundary, precondition violation, decoy. Fail rate <= delta
3. Archived-regression R(h): previously solved tasks. Damage <= beta

Commit only if all three pass. Otherwise refine or reject.
$0.00, pure stdlib, deterministic.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable


@dataclass
class Hypothesis:
    """A candidate lesson/hypothesis for persistent adoption."""
    hypothesis_id: str
    precondition: str  # when it applies (explicit, testable)
    behavior_change: str  # what the agent does differently
    expected_effect: str  # measurable outcome
    verifier: str  # executable check name
    origin: str = "candidate"
    created_at: int = field(default_factory=lambda: int(time.time()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProbeResult:
    """Result of a single probe run."""
    probe_type: str  # "target_transfer" | "falsification" | "archived_regression"
    passed: bool
    score: float
    details: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FGSEDecision:
    """Gate decision for a hypothesis."""
    hypothesis_id: str
    decision: str  # "commit" | "refine" | "reject"
    target_transfer: ProbeResult
    falsification: ProbeResult
    archived_regression: ProbeResult
    reason: str
    created_at: int = field(default_factory=lambda: int(time.time()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Defaults from the paper
DEFAULT_ETA = 0.03      # min target transfer gain
DEFAULT_DELTA = 0.05    # max falsification failure rate
DEFAULT_BETA = 0.01     # max archived regression damage
DEFAULT_TARGET_PROBES = 8
DEFAULT_FALSIFICATION_PROBES = 16
DEFAULT_REGRESSION_PROBES = 16


class FGSEGate:
    """Falsification-Gated Self-Evolution gate.

    Evaluates candidate hypotheses before any persistent write to memory,
    skill store, or evolution lab.
    """

    def __init__(self, paths=None, eta: float = DEFAULT_ETA, delta: float = DEFAULT_DELTA,
                 beta: float = DEFAULT_BETA):
        from . import get_paths
        self.paths = paths or get_paths()
        self.eta = eta
        self.delta = delta
        self.beta = beta
        self._init_table()

    def _connect(self):
        conn = sqlite3.connect(self.paths.missions_db, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_table(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS fgse_decisions (
                    hypothesis_id TEXT PRIMARY KEY,
                    decision TEXT NOT NULL,
                    target_transfer_score REAL NOT NULL,
                    falsification_fail_rate REAL NOT NULL,
                    archived_regression_damage REAL NOT NULL,
                    reason TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    def evaluate(
        self,
        hypothesis: Hypothesis,
        target_transfer_result: ProbeResult,
        falsification_result: ProbeResult,
        archived_regression_result: ProbeResult,
    ) -> FGSEDecision:
        """Evaluate a hypothesis through the three gates.

        Returns FGSEDecision with commit/refine/reject.
        """
        h_id = hypothesis.hypothesis_id

        # Gate 1: Target-transfer — require gain >= eta
        transfer_ok = target_transfer_result.passed and target_transfer_result.score >= self.eta

        # Gate 2: Falsification — fail rate <= delta
        falsification_fail_rate = 1.0 - falsification_result.score
        falsification_ok = falsification_result.passed and falsification_fail_rate <= self.delta + 1e-9

        # Gate 3: Archived regression — damage <= beta
        regression_ok = archived_regression_result.passed and archived_regression_result.score <= self.beta + 1e-9

        # Decision logic
        if transfer_ok and falsification_ok and regression_ok:
            decision = "commit"
            reason = (
                f"All gates pass: transfer_gain={target_transfer_result.score:.3f}>=eta={self.eta}, "
                f"falsification_fail_rate={1-falsification_result.score:.3f}<=delta={self.delta}, "
                f"regression_damage={archived_regression_result.score:.3f}<=beta={self.beta}"
            )
        elif not transfer_ok:
            decision = "refine"
            reason = (
                f"Target-transfer failed: gain={target_transfer_result.score:.3f}<eta={self.eta} "
                f"or probe failed={not target_transfer_result.passed}. Refine precondition."
            )
        elif not falsification_ok:
            decision = "refine"
            reason = (
                f"Falsification failed: fail_rate={1-falsification_result.score:.3f}>delta={self.delta} "
                f"or probe failed={not falsification_result.passed}. Refine to separable cases."
            )
        else:
            decision = "reject"
            reason = (
                f"Archived regression failed: damage={archived_regression_result.score:.3f}>beta={self.beta}. "
                f"Hypothesis causes regression."
            )

        result = FGSEDecision(
            hypothesis_id=h_id,
            decision=decision,
            target_transfer=target_transfer_result,
            falsification=falsification_result,
            archived_regression=archived_regression_result,
            reason=reason,
        )

        # Persist the decision
        self._record(result)

        return result

    def _record(self, decision: FGSEDecision) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO fgse_decisions
                (hypothesis_id, decision, target_transfer_score, falsification_fail_rate,
                 archived_regression_damage, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision.hypothesis_id,
                    decision.decision,
                    decision.target_transfer.score,
                    1.0 - decision.falsification.score,
                    decision.archived_regression.score,
                    decision.reason,
                    decision.created_at,
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def get_decision(self, hypothesis_id: str) -> FGSEDecision | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM fgse_decisions WHERE hypothesis_id = ?", (hypothesis_id,)
            ).fetchone()
            if not row:
                return None
            return FGSEDecision(
                hypothesis_id=row["hypothesis_id"],
                decision=row["decision"],
                target_transfer=ProbeResult("target_transfer", True, row["target_transfer_score"]),
                falsification=ProbeResult("falsification", True, row["falsification_fail_rate"]),
                archived_regression=ProbeResult("archived_regression", True, row["archived_regression_damage"]),
                reason=row["reason"],
            )
        finally:
            conn.close()

    def list_decisions(self, limit: int = 20) -> list[FGSEDecision]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM fgse_decisions ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [
                FGSEDecision(
                    hypothesis_id=r["hypothesis_id"],
                    decision=r["decision"],
                    target_transfer=ProbeResult("target_transfer", True, r["target_transfer_score"]),
                    falsification=ProbeResult("falsification", True, r["falsification_fail_rate"]),
                    archived_regression=ProbeResult("archived_regression", True, r["archived_regression_damage"]),
                    reason=r["reason"],
                )
                for r in rows
            ]
        finally:
            conn.close()


def fgse_gate(
    hypothesis: Hypothesis,
    target_transfer: ProbeResult,
    falsification: ProbeResult,
    archived_regression: ProbeResult,
    paths=None,
) -> FGSEDecision:
    """Convenience: run FGSE gate on a hypothesis."""
    gate = FGSEGate(paths)
    return gate.evaluate(hypothesis, target_transfer, falsification, archived_regression)
