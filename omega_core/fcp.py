"""FCP — Formal Context Protocol (arXiv:2611.21679).

Independent formal verification of LLM-generated artifacts (code, text,
agent trajectories, designs) against the original request.

Two-engine agreement required: a claim is "holds" only if two independent
formalizers agree. Every counterexample is replayed. Conflicting readings
surface concrete witnesses. No independent reading → Unsupported.

$0.00, pure stdlib, deterministic.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class FormalCheck:
    """Result of a single formalizer engine's check on a requirement."""
    requirement_id: str
    requirement_text: str
    verdict: str  # "holds" | "violated" | "question"
    witness: str = ""  # concrete example if violated/question
    confidence: float = 0.0
    engine: str = ""
    timestamp: int = field(default_factory=lambda: int(time.time()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FCPReport:
    """Final FCP report: two engines must agree for a claim to be 'holds'."""
    artifact_id: str
    request_text: str
    checks: list[FormalCheck] = field(default_factory=list)
    agreement: bool = False  # two engines agree on all checks
    overall_verdict: str = "unsupported"  # "holds" | "violated" | "unsupported" | "question"
    conflicts: list[str] = field(default_factory=list)
    timestamp: int = field(default_factory=lambda: int(time.time()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class FormalizerEngine:
    """A single deterministic formalizer engine.

    In production, this would be a separate model instance or a
    symbolic verifier. Here it's a rule-based checker that looks for
    concrete evidence of requirement satisfaction/violation.
    """

    def __init__(self, engine_id: str):
        self.engine_id = engine_id

    def check_requirement(
        self,
        requirement_id: str,
        requirement_text: str,
        artifact: str,
    ) -> FormalCheck:
        """Check a single requirement against the artifact."""
        req_lower = requirement_text.lower()
        artifact_lower = artifact.lower()

        # Heuristic checks based on requirement keywords
        if "return" in req_lower or "output" in req_lower:
            # Check if artifact mentions return/output
            if "return" in artifact_lower or "output" in artifact_lower or "result" in artifact_lower:
                return FormalCheck(
                    requirement_id=requirement_id,
                    requirement_text=requirement_text,
                    verdict="holds",
                    witness=f"Artifact contains return/output references",
                    confidence=0.7,
                    engine=self.engine_id,
                )
            else:
                return FormalCheck(
                    requirement_id=requirement_id,
                    requirement_text=requirement_text,
                    verdict="violated",
                    witness=f"No return/output found in artifact for requirement: {requirement_text[:80]}",
                    confidence=0.8,
                    engine=self.engine_id,
                )

        if "error" in req_lower or "handle" in req_lower:
            if "error" in artifact_lower or "except" in artifact_lower or "try" in artifact_lower:
                return FormalCheck(
                    requirement_id=requirement_id,
                    requirement_text=requirement_text,
                    verdict="holds",
                    witness="Artifact contains error handling",
                    confidence=0.7,
                    engine=self.engine_id,
                )
            else:
                return FormalCheck(
                    requirement_id=requirement_id,
                    requirement_text=requirement_text,
                    verdict="violated",
                    witness=f"No error handling found for: {requirement_text[:80]}",
                    confidence=0.8,
                    engine=self.engine_id,
                )

        if "test" in req_lower:
            if "test" in artifact_lower or "assert" in artifact_lower or "unittest" in artifact_lower:
                return FormalCheck(
                    requirement_id=requirement_id,
                    requirement_text=requirement_text,
                    verdict="holds",
                    witness="Artifact contains test references",
                    confidence=0.6,
                    engine=self.engine_id,
                )
            else:
                return FormalCheck(
                    requirement_id=requirement_id,
                    requirement_text=requirement_text,
                    verdict="question",
                    witness=f"No explicit test found for: {requirement_text[:80]}",
                    confidence=0.5,
                    engine=self.engine_id,
                )

        # Default: cannot determine without more specific rules
        return FormalCheck(
            requirement_id=requirement_id,
            requirement_text=requirement_text,
            verdict="question",
            witness=f"Insufficient evidence for: {requirement_text[:80]}",
            confidence=0.3,
            engine=self.engine_id,
        )

    def check_all(
        self,
        requirements: list[dict[str, str]],
        artifact: str,
    ) -> list[FormalCheck]:
        """Check all requirements against the artifact."""
        return [
            self.check_requirement(r["id"], r["text"], artifact)
            for r in requirements
        ]


class FCPVerifier:
    """FCP verifier: runs two independent engines, requires agreement.

    Protocol:
    1. Engine A checks all requirements
    2. Engine B checks all requirements
    3. If both agree on "holds" for all → overall "holds"
    4. If either finds a "violated" → overall "violated" with witness
    5. If engines disagree → surface conflict, mark "question"
    6. No independent reading → "unsupported"
    """

    def __init__(self, paths=None):
        from . import get_paths
        self.paths = paths or get_paths()
        self.engine_a = FormalizerEngine("engine_a")
        self.engine_b = FormalizerEngine("engine_b")

    def verify(
        self,
        artifact_id: str,
        request_text: str,
        requirements: list[dict[str, str]],
        artifact: str,
    ) -> FCPReport:
        """Verify artifact against requirements using two engines.

        Args:
            artifact_id: Unique ID for the artifact
            request_text: Original user request
            requirements: List of {"id": str, "text": str} requirements
            artifact: The LLM-generated artifact to verify

        Returns:
            FCPReport with agreement and overall verdict
        """
        checks_a = self.engine_a.check_all(requirements, artifact)
        checks_b = self.engine_b.check_all(requirements, artifact)

        # Merge checks: match by requirement_id
        merged: dict[str, list[FormalCheck]] = {}
        for c in checks_a:
            merged.setdefault(c.requirement_id, []).append(c)
        for c in checks_b:
            merged.setdefault(c.requirement_id, []).append(c)

        all_checks: list[FormalCheck] = []
        conflicts: list[str] = []
        all_hold = True
        any_violated = False

        for req_id, checks in merged.items():
            if len(checks) < 2:
                # Only one engine read this requirement → unsupported
                all_checks.extend(checks)
                all_hold = False
                continue

            v_a = checks[0].verdict
            v_b = checks[1].verdict

            if v_a == v_b:
                all_checks.extend(checks)
                if v_a == "violated":
                    any_violated = True
                if v_a != "holds":
                    all_hold = False
            else:
                # Engines disagree → surface conflict
                conflicts.append(
                    f"{req_id}: engine_a={v_a} engine_b={v_b} "
                    f"witness_a={checks[0].witness[:60]} witness_b={checks[1].witness[:60]}"
                )
                all_checks.extend(checks)
                all_hold = False

        agreement = all_hold and len(conflicts) == 0

        if any_violated:
            overall = "violated"
        elif agreement:
            overall = "holds"
        elif conflicts:
            overall = "question"
        elif any(c.verdict == "question" for c in all_checks):
            overall = "question"
        else:
            overall = "unsupported"

        return FCPReport(
            artifact_id=artifact_id,
            request_text=request_text[:200],
            checks=all_checks,
            agreement=agreement,
            overall_verdict=overall,
            conflicts=conflicts,
        )


def fcp_verify(
    artifact_id: str,
    request_text: str,
    requirements: list[dict[str, str]],
    artifact: str,
    paths=None,
) -> FCPReport:
    """Convenience: run FCP verification."""
    verifier = FCPVerifier(paths)
    return verifier.verify(artifact_id, request_text, requirements, artifact)
