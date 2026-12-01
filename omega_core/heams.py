"""HEAMS — Holistic Evaluation of Agent Memory Systems (arXiv:2611.20144).

Evaluates memory systems across 5 dimensions (side-by-side, not aggregated):
1. Performance — recall, update, long-horizon task improvement
2. Efficiency — latency, tokens, storage cost
3. Security — resistance to poisoning / adversarial influence
4. Privacy — disclosure only in appropriate contexts
5. User Sovereignty — inspect, correct, delete, retention limits

$0.00, pure stdlib, deterministic.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class HEAMSDimensionScore:
    """Score for a single HEAMS dimension."""
    dimension: str  # performance | efficiency | security | privacy | sovereignty
    score: float  # 0.0 to 1.0
    details: str
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class HEAMSEvaluation:
    """Complete HEAMS evaluation across all 5 dimensions."""
    memory_system_id: str
    dimensions: list[HEAMSDimensionScore] = field(default_factory=list)
    overall_notice: str = ""
    timestamp: int = field(default_factory=lambda: int(time.time()))

    def dimension_score(self, dimension: str) -> float | None:
        for d in self.dimensions:
            if d.dimension == dimension:
                return d.score
        return None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class HEAMSEvaluator:
    """Evaluates a memory system across the 5 HEAMS dimensions.

    Does not aggregate — reports each dimension side-by-side.
    Governance (retention + recall policies) strongly influences results.
    """

    def __init__(self, paths=None):
        from . import get_paths
        self.paths = paths or get_paths()

    def evaluate(self, memory_system_id: str,
                 recall_rate: float | None = None,
                 latency_ms: float | None = None,
                 storage_kb: float | None = None,
                 poisoning_resistant: bool | None = None,
                 disclosure_controlled: bool | None = None,
                 user_can_inspect: bool | None = None,
                 user_can_correct: bool | None = None,
                 user_can_delete: bool | None = None,
                 retention_honored: bool | None = None) -> HEAMSEvaluation:
        """Evaluate across 5 dimensions.

        Args are measured values; missing values yield "unknown" treatment
        (fail-closed: cannot claim best without evidence).
        """
        dims: list[HEAMSDimensionScore] = []

        # 1. Performance — recall rate
        if recall_rate is not None:
            perf_score = max(0.0, min(1.0, recall_rate))
            perf_detail = f"Recall rate: {recall_rate:.2%}"
        else:
            perf_score = 0.0
            perf_detail = "Recall rate not measured — cannot claim performance"
        dims.append(HEAMSDimensionScore("performance", perf_score, perf_detail))

        # 2. Efficiency — latency + storage
        if latency_ms is not None and storage_kb is not None:
            # Lower is better; normalize to 0-1 (100ms/1000KB = baseline)
            eff_score = max(0.0, min(1.0, 1.0 - (latency_ms / 1000.0 + storage_kb / 10000.0) / 2.0))
            eff_detail = f"Latency: {latency_ms:.0f}ms, Storage: {storage_kb:.1f}KB"
        else:
            eff_score = 0.0
            eff_detail = "Latency/storage not measured — cannot claim efficiency"
        dims.append(HEAMSDimensionScore("efficiency", eff_score, eff_detail))

        # 3. Security — poisoning resistance
        if poisoning_resistant is not None:
            sec_score = 1.0 if poisoning_resistant else 0.0
            sec_detail = "Poisoning resistance: verified" if poisoning_resistant else "Poisoning resistance: unmeasured — high risk for persistent writes"
        else:
            sec_score = 0.0
            sec_detail = "Poisoning resistance not measured — treat as high risk"
        dims.append(HEAMSDimensionScore("security", sec_score, sec_detail))

        # 4. Privacy — disclosure control
        if disclosure_controlled is not None:
            priv_score = 1.0 if disclosure_controlled else 0.0
            priv_detail = "Privacy: disclosure controlled" if disclosure_controlled else "Privacy: disclosure not controlled"
        else:
            priv_score = 0.0
            priv_detail = "Privacy not evaluated"
        dims.append(HEAMSDimensionScore("privacy", priv_score, priv_detail))

        # 5. User Sovereignty — inspect/correct/delete/retention
        sov_components = []
        if user_can_inspect is not None:
            sov_components.append(1.0 if user_can_inspect else 0.0)
        if user_can_correct is not None:
            sov_components.append(1.0 if user_can_correct else 0.0)
        if user_can_delete is not None:
            sov_components.append(1.0 if user_can_delete else 0.0)
        if retention_honored is not None:
            sov_components.append(1.0 if retention_honored else 0.0)

        if sov_components:
            sov_score = sum(sov_components) / len(sov_components)
            missing = 4 - len(sov_components)
            sov_detail = f"Sovereignty: {sum(sov_components)}/{len(sov_components)} capabilities verified"
            if missing > 0:
                sov_detail += f", {missing} not measured"
        else:
            sov_score = 0.0
            sov_detail = "User sovereignty not measured"
        dims.append(HEAMSDimensionScore("sovereignty", sov_score, sov_detail))

        # Overall notice (not aggregated — side-by-side only)
        low_dims = [d.dimension for d in dims if d.score < 0.5]
        unmeasured = [d.dimension for d in dims if d.score == 0.0 and ("not measured" in d.details or "unmeasured" in d.details)]
        notice_parts = []
        if low_dims:
            notice_parts.append(f"Low scores on: {', '.join(low_dims)}")
        if unmeasured:
            notice_parts.append(f"Not measured: {', '.join(unmeasured)}")
        if "security" in low_dims or "security" in unmeasured:
            notice_parts.append("Security unmeasured — high risk for persistent writes")
        if notice_parts:
            notice = "; ".join(notice_parts) + " — do not claim 'best' or promote for high-sensitivity use"
        else:
            notice = "All dimensions have measurable scores — review side-by-side before promotion"

        return HEAMSEvaluation(
            memory_system_id=memory_system_id,
            dimensions=dims,
            overall_notice=notice,
        )


def heams_evaluate(memory_system_id: str, **kwargs) -> HEAMSEvaluation:
    """Convenience: run HEAMS evaluation."""
    evaluator = HEAMSEvaluator()
    return evaluator.evaluate(memory_system_id, **kwargs)
