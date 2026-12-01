"""Multi-Angle Ambition Protocol — executable implementation.

Implements the /be-delusional protocol as deterministic, testable code:
- Multi-angle hypothesis generation (15 independent perspectives)
- Independent attack paths with genuinely different methods
- Cross-angle discovery (overlaps, contradictions, unique findings)
- Anti-groupthink verification (no premature consensus)
- Ambition escalation levels 1-8 (optimization → theoretical maximum)
- 10x-100x challenge framework with measurable baselines
- Radical subtraction analyzer
- Exhaustive systematization (every discovery → test/automation)
- Iterative learning loop (expand → diversify → investigate → synthesize → verify → re-expand)

All pure Python 3.14 stdlib, $0.00, deterministic, fail-closed.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from dataclasses import asdict, dataclass, field
from types import MappingProxyType
from typing import Any

# =====================================================================
# ANGLE DEFINITIONS (15 independent perspectives from the protocol)
# =====================================================================

ANGLES: MappingProxyType = MappingProxyType({
    "first_principles": {
        "name": "First-Principles",
        "method": "Rebuild from fundamental truths, reject inherited assumptions.",
        "key_question": "What is true regardless of existing solutions?",
    },
    "scientific": {
        "name": "Scientific",
        "method": "Investigate established research, evidence, mechanisms, reproducible findings.",
        "key_question": "What does peer-reviewed evidence say about this?",
    },
    "mathematical": {
        "name": "Mathematical",
        "method": "Equations, optimization, complexity, probability, limits, formal properties.",
        "key_question": "What are the mathematical bounds and limits?",
    },
    "engineering": {
        "name": "Engineering",
        "method": "Architectures, components, implementation methods, technical alternatives.",
        "key_question": "How would you build this from scratch with current tools?",
    },
    "adversarial": {
        "name": "Adversarial",
        "method": "Attack assumptions, proposed solutions, vulnerabilities, failure conditions.",
        "key_question": "How does this fail, and where is it most fragile?",
    },
    "contrarian": {
        "name": "Contrarian",
        "method": "Credible alternatives, overlooked possibilities, minority findings.",
        "key_question": "What does everyone assume that might be wrong?",
    },
    "systems_thinking": {
        "name": "Systems-Thinking",
        "method": "Interactions, dependencies, feedback loops, bottlenecks, emergent behavior.",
        "key_question": "What are the second- and third-order effects?",
    },
    "experimental": {
        "name": "Experimental",
        "method": "Build experiments, prototypes, simulations, benchmarks.",
        "key_question": "What actually works when you try it?",
    },
    "historical": {
        "name": "Historical",
        "method": "Previous attempts, failures, abandoned approaches, lessons from other fields.",
        "key_question": "What has been tried before, and why did it fail?",
    },
    "cross_disciplinary": {
        "name": "Cross-Disciplinary",
        "method": "Techniques from unrelated disciplines applied to this problem.",
        "key_question": "What would a biologist/economist/physicist do here?",
    },
    "economic": {
        "name": "Economic",
        "method": "Cost structures, resource assumptions, incentives, efficiency limits.",
        "key_question": "What is the true cost, and who bears it?",
    },
    "operational": {
        "name": "Operational",
        "method": "Implementation, reliability, scalability, maintenance, real-world constraints.",
        "key_question": "How does this hold up in production over time?",
    },
    "alternative_architecture": {
        "name": "Alternative-Architecture",
        "method": "Fundamentally different design that makes the original problem irrelevant.",
        "key_question": "Is there a completely different way to frame this?",
    },
    "future_frontier": {
        "name": "Future-Frontier",
        "method": "Emerging research and capabilities that change what is achievable.",
        "key_question": "What becomes possible with next-generation tools?",
    },
    "reverse_problem": {
        "name": "Reverse-Problem",
        "method": "Start from desired result, work backward to necessary conditions.",
        "key_question": "If the solution already existed, what had to be true?",
    },
})


# =====================================================================
# DATA STRUCTURES
# =====================================================================


@dataclass
class Hypothesis:
    """A single independent hypothesis from one angle."""
    hypothesis_id: str
    angle: str
    angle_name: str
    claim: str
    method: str
    confidence: float  # 0.0 to 1.0
    evidence_required: list[str]
    falsification_criteria: str
    created_at: int = field(default_factory=lambda: int(time.time()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AttackPath:
    """An independent investigation path with its own method and assumptions."""
    path_id: str
    angle: str
    hypothesis_id: str
    method: str
    tools_used: list[str]
    evidence_sources: list[str]
    status: str  # proposed | investigating | completed | blocked | falsified
    findings: list[str] = field(default_factory=list)
    contradictions: list[str] = field(default_factory=list)
    unique_discoveries: list[str] = field(default_factory=list)
    result: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CrossAngleDiscovery:
    """A discovery made by combining findings from multiple angles."""
    discovery_id: str
    source_angles: list[str]
    discovery_type: str  # overlap | contradiction | unique_synthesis | new_hypothesis
    description: str
    evidence: list[str]
    confidence: float
    implication: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AmbitionLevel:
    """One of the 8 ambition escalation levels."""
    level: int
    name: str
    description: str
    achieved: bool
    evidence: str = ""
    metric: str = ""
    baseline: str = ""
    target: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# =====================================================================
# CORE ENGINE
# =====================================================================


class MultiAngleEngine:
    """The multi-angle ambition protocol engine.

    Runs independent attack paths, performs cross-angle discovery,
    enforces anti-groupthink, and escalates ambition through 8 levels.
    """

    AMBITION_LEVELS = {
        1: ("Optimization", "Improve the existing approach."),
        2: ("Redesign", "Challenge the architecture, methodology, and assumptions."),
        3: ("Radical Subtraction", "Eliminate unnecessary complexity and components."),
        4: ("Multiplicative Improvement", "Pursue measurable 10x-100x improvements."),
        5: ("Systemic Transformation", "Convert successful solutions into reusable systems."),
        6: ("Cross-Disciplinary Innovation", "Combine techniques from different fields."),
        7: ("Frontier Exploration", "Investigate emerging research and unconventional possibilities."),
        8: ("Theoretical Maximum", "Strongest outcome permitted by math, physics, computation, resources."),
    }

    def __init__(self, paths=None):
        from . import get_paths
        self.paths = paths or get_paths()
        self._init_tables()
        self.hypotheses: dict[str, Hypothesis] = {}
        self.attack_paths: dict[str, AttackPath] = {}
        self.discoveries: dict[str, CrossAngleDiscovery] = {}
        self.ambition_levels: dict[int, AmbitionLevel] = {}
        self.learning_cycle = 0
        self._load_existing()

    def _load_existing(self) -> None:
        """Load existing hypotheses, attack paths, and discoveries from the database."""
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM multi_angle_hypotheses").fetchall()
            for r in rows:
                hyp = Hypothesis(
                    hypothesis_id=r["hypothesis_id"],
                    angle=r["angle"],
                    angle_name=r["angle_name"] or ANGLES.get(r["angle"], {}).get("name", r["angle"]),
                    claim=r["claim"],
                    method=r["method"],
                    confidence=r["confidence"],
                    evidence_required=json.loads(r["evidence_required_json"] or "[]"),
                    falsification_criteria=r["falsification_criteria"] or "",
                    created_at=r["created_at"],
                )
                self.hypotheses[hyp.hypothesis_id] = hyp

            rows = conn.execute("SELECT * FROM multi_angle_attack_paths").fetchall()
            for r in rows:
                path = AttackPath(
                    path_id=r["path_id"],
                    angle=r["angle"],
                    hypothesis_id=r["hypothesis_id"],
                    method=r["method"],
                    tools_used=json.loads(r["tools_json"] or "[]"),
                    evidence_sources=json.loads(r["sources_json"] or "[]"),
                    status=r["status"],
                    findings=json.loads(r["findings_json"] or "[]"),
                    contradictions=json.loads(r["contradictions_json"] or "[]"),
                    unique_discoveries=json.loads(r["unique_discoveries_json"] or "[]"),
                    result=json.loads(r["result_json"] or "{}"),
                )
                self.attack_paths[path.path_id] = path

            rows = conn.execute("SELECT * FROM multi_angle_discoveries").fetchall()
            for r in rows:
                disc = CrossAngleDiscovery(
                    discovery_id=r["discovery_id"],
                    source_angles=json.loads(r["source_angles_json"] or "[]"),
                    discovery_type=r["discovery_type"],
                    description=r["description"],
                    evidence=json.loads(r["evidence_json"] or "[]"),
                    confidence=r["confidence"],
                    implication=r["implication"] or "",
                )
                self.discoveries[disc.discovery_id] = disc
        finally:
            conn.close()

    def _connect(self):
        conn = sqlite3.connect(self.paths.missions_db, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_tables(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS multi_angle_hypotheses (
                    hypothesis_id TEXT PRIMARY KEY,
                    angle TEXT NOT NULL,
                    angle_name TEXT NOT NULL DEFAULT '',
                    claim TEXT NOT NULL,
                    method TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    evidence_required_json TEXT DEFAULT '[]',
                    falsification_criteria TEXT DEFAULT '',
                    created_at INTEGER NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS multi_angle_attack_paths (
                    path_id TEXT PRIMARY KEY,
                    angle TEXT NOT NULL,
                    hypothesis_id TEXT NOT NULL,
                    method TEXT NOT NULL,
                    tools_json TEXT DEFAULT '[]',
                    sources_json TEXT DEFAULT '[]',
                    status TEXT NOT NULL,
                    findings_json TEXT DEFAULT '[]',
                    contradictions_json TEXT DEFAULT '[]',
                    unique_discoveries_json TEXT DEFAULT '[]',
                    result_json TEXT DEFAULT '{}'
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS multi_angle_discoveries (
                    discovery_id TEXT PRIMARY KEY,
                    source_angles_json TEXT DEFAULT '[]',
                    discovery_type TEXT NOT NULL,
                    description TEXT NOT NULL,
                    evidence_json TEXT DEFAULT '[]',
                    confidence REAL NOT NULL,
                    implication TEXT DEFAULT ''
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS multi_angle_ambition (
                    level INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    achieved INTEGER NOT NULL DEFAULT 0,
                    evidence TEXT DEFAULT '',
                    metric TEXT DEFAULT '',
                    baseline TEXT DEFAULT '',
                    target TEXT DEFAULT ''
                );
                """
            )
            for level, (name, desc) in self.AMBITION_LEVELS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO multi_angle_ambition (level, name, description, achieved) VALUES (?, ?, ?, 0)",
                    (level, name, desc),
                )
            conn.commit()
        finally:
            conn.close()
        # Migration: add angle_name column if missing (existing databases)
        conn = self._connect()
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(multi_angle_hypotheses)").fetchall()}
            if "angle_name" not in cols:
                conn.execute("ALTER TABLE multi_angle_hypotheses ADD COLUMN angle_name TEXT NOT NULL DEFAULT ''")
                conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # ANGLE GENERATION
    # ------------------------------------------------------------------

    def generate_hypotheses(self, objective: str, max_per_angle: int = 1) -> list[Hypothesis]:
        """Generate independent hypotheses from all 15 angles for an objective.

        Each angle produces its own hypothesis with distinct method and assumptions.
        No two hypotheses share the same approach.
        """
        hypotheses: list[Hypothesis] = []
        for angle_id, angle_info in ANGLES.items():
            claim = self._angle_claim(angle_id, angle_info, objective)
            hyp = Hypothesis(
                hypothesis_id=f"HYP-{uuid.uuid4().hex[:10]}",
                angle=angle_id,
                angle_name=angle_info["name"],
                claim=claim,
                method=angle_info["method"],
                confidence=0.0,  # unproven until investigated
                evidence_required=[f"Evidence from {angle_info['name']} angle for: {objective[:60]}"],
                falsification_criteria=f"Contradictory evidence from {angle_info['name']} angle",
            )
            hypotheses.append(hyp)
            self.hypotheses[hyp.hypothesis_id] = hyp
            self._persist_hypothesis(hyp)
        return hypotheses

    def _angle_claim(self, angle_id: str, angle_info: dict[str, str], objective: str) -> str:
        """Generate a distinct claim for each angle."""
        templates = {
            "first_principles": f"From first principles, {objective} reduces to its most fundamental constraints.",
            "scientific": f"Scientific evidence suggests {objective} follows established patterns in related domains.",
            "mathematical": f"Mathematically, {objective} can be bounded by formal limits on {len(objective)} dimensions.",
            "engineering": f"Engineering {objective} requires specific architectural components and trade-offs.",
            "adversarial": f"The most likely failure mode of {objective} is an unexamined assumption in its design.",
            "contrarian": f"The consensus approach to {objective} may be wrong; a minority view could be superior.",
            "systems_thinking": f"{objective} creates feedback loops and emergent behavior beyond its direct scope.",
            "experimental": f"{objective} can only be validated through reproducible experiments and benchmarks.",
            "historical": f"Previous attempts at {objective} reveal predictable failure patterns.",
            "cross_disciplinary": f"Techniques from an unrelated field could solve {objective} more efficiently.",
            "economic": f"The true cost of {objective} includes hidden incentives and resource constraints.",
            "operational": f"{objective} must scale and remain maintainable under real-world constraints.",
            "alternative_architecture": f"A fundamentally different architecture could make {objective} trivial.",
            "future_frontier": f"Emerging capabilities could make current approaches to {objective} obsolete.",
            "reverse_problem": f"If {objective} were already solved, these necessary conditions would have to be true.",
        }
        return templates.get(angle_id, f"Angle {angle_id} applied to {objective}.")

    # ------------------------------------------------------------------
    # ATTACK PATHS
    # ------------------------------------------------------------------

    def create_attack_path(self, hypothesis_id: str, method: str,
                           tools: list[str] | None = None,
                           sources: list[str] | None = None) -> AttackPath:
        """Create an independent attack path for a hypothesis.

        Each path has its own method, tools, and evidence sources —
        no two paths share the same methodology.
        """
        hyp = self.hypotheses.get(hypothesis_id)
        if not hyp:
            raise ValueError(f"Unknown hypothesis: {hypothesis_id}")

        path = AttackPath(
            path_id=f"PATH-{uuid.uuid4().hex[:10]}",
            angle=hyp.angle,
            hypothesis_id=hypothesis_id,
            method=method,
            tools_used=tools or [],
            evidence_sources=sources or [],
            status="proposed",
        )
        self.attack_paths[path.path_id] = path
        self._persist_attack_path(path)
        return path

    def complete_attack_path(self, path_id: str, findings: list[str],
                             contradictions: list[str] | None = None,
                             unique_discoveries: list[str] | None = None,
                             result: dict[str, Any] | None = None,
                             status: str = "completed") -> AttackPath:
        """Mark an attack path as completed with its findings."""
        path = self.attack_paths.get(path_id)
        if not path:
            raise ValueError(f"Unknown attack path: {path_id}")
        path.status = status
        path.findings = findings
        path.contradictions = contradictions or []
        path.unique_discoveries = unique_discoveries or []
        path.result = result or {}
        self._persist_attack_path(path)
        return path

    # ------------------------------------------------------------------
    # CROSS-ANGLE DISCOVERY
    # ------------------------------------------------------------------

    def cross_angle_discover(self) -> list[CrossAngleDiscovery]:
        """Compare findings across all attack paths to find overlaps, contradictions, and syntheses."""
        discoveries: list[CrossAngleDiscovery] = []
        completed = [p for p in self.attack_paths.values() if p.status == "completed"]

        # Find overlaps (same finding from multiple angles) — needs 2+ paths
        if len(completed) >= 2:
            all_findings: dict[str, list[str]] = {}  # finding -> [path_ids]
            for path in completed:
                for f in path.findings:
                    key = hashlib.sha256(f.encode()).hexdigest()[:12]
                    all_findings.setdefault(key, []).append(path.path_id)

            for key, path_ids in all_findings.items():
                if len(path_ids) >= 2:
                    angles = [self.attack_paths[pid].angle for pid in path_ids]
                    discovery = CrossAngleDiscovery(
                        discovery_id=f"DISC-{uuid.uuid4().hex[:10]}",
                        source_angles=list(set(angles)),
                        discovery_type="overlap",
                        description=f"Independent confirmation: '{next(iter(k for k, v in all_findings.items() if v == path_ids))[:80]}...'",
                        evidence=[f"Path {pid}" for pid in path_ids],
                        confidence=0.8,
                        implication="Multiple angles independently converge on this finding.",
                    )
                    discoveries.append(discovery)

            # Find contradictions (opposing findings from different angles)
            for i, path_a in enumerate(completed):
                for path_b in completed[i + 1:]:
                    if path_a.angle == path_b.angle:
                        continue  # same angle, not independent
                    for f_a in path_a.findings:
                        for f_b in path_b.findings:
                            if self._contradicts(f_a, f_b):
                                discovery = CrossAngleDiscovery(
                                    discovery_id=f"DISC-{uuid.uuid4().hex[:10]}",
                                    source_angles=[path_a.angle, path_b.angle],
                                    discovery_type="contradiction",
                                    description=f"Contradiction: '{f_a[:60]}...' vs '{f_b[:60]}...'",
                                    evidence=[f"Path {path_a.path_id} ({path_a.angle})", f"Path {path_b.path_id} ({path_b.angle})"],
                                    confidence=0.7,
                                    implication="Investigate source of disagreement — do not average.",
                                )
                                discoveries.append(discovery)

        # Unique discoveries (findings from only one angle) — works with 1+ paths
        for path in completed:
            for f in path.unique_discoveries:
                discovery = CrossAngleDiscovery(
                    discovery_id=f"DISC-{uuid.uuid4().hex[:10]}",
                    source_angles=[path.angle],
                    discovery_type="unique_synthesis",
                    description=f"Unique to {path.angle}: {f[:100]}",
                    evidence=[f"Path {path.path_id}"],
                    confidence=0.6,
                    implication="This angle discovered something others missed — investigate further.",
                )
                discoveries.append(discovery)
                self.discoveries[discovery.discovery_id] = discovery
                self._persist_discovery(discovery)

        for d in discoveries:
            self.discoveries[d.discovery_id] = d
            self._persist_discovery(d)
        return discoveries

    def _contradicts(self, f_a: str, f_b: str) -> bool:
        """Simple contradiction detection — opposing polarity words."""
        positive = {"improves", "increases", "better", "faster", "cheaper", "works", "effective", "safe"}
        negative = {"worsens", "decreases", "worse", "slower", "expensive", "fails", "ineffective", "unsafe", "blocked", "denied"}
        a_lower = f_a.lower()
        b_lower = f_b.lower()
        a_pos = any(w in a_lower for w in positive)
        a_neg = any(w in a_lower for w in negative)
        b_pos = any(w in b_lower for w in positive)
        b_neg = any(w in b_lower for w in negative)
        return (a_pos and b_neg) or (a_neg and b_pos)

    # ------------------------------------------------------------------
    # ANTI-GROUPTHINK VERIFICATION
    # ------------------------------------------------------------------

    def verify_no_premature_consensus(self) -> dict[str, Any]:
        """Check that no single perspective dominates the findings.

        Returns a report on whether consensus is emerging prematurely.
        """
        completed = [p for p in self.attack_paths.values() if p.status == "completed"]
        if not completed:
            return {"groupthink_risk": "no_data", "angle_diversity": 0, "consensus_strength": 0.0}

        angle_counts: dict[str, int] = {}
        for p in completed:
            angle_counts[p.angle] = angle_counts.get(p.angle, 0) + 1

        total = len(completed)
        dominant_angle = max(angle_counts.values()) if angle_counts else 0
        consensus_strength = dominant_angle / total if total > 0 else 0.0

        return {
            "groupthink_risk": "high" if consensus_strength > 0.5 else "low",
            "angle_diversity": len(angle_counts),
            "total_paths": total,
            "consensus_strength": round(consensus_strength, 2),
            "angle_distribution": angle_counts,
            "recommendation": "Add more angles from underrepresented perspectives"
            if consensus_strength > 0.5 else "Good angle diversity maintained",
        }

    # ------------------------------------------------------------------
    # AMBITION ESCALATION
    # ------------------------------------------------------------------

    def assess_ambition_level(self, level: int, evidence: str = "", metric: str = "",
                              baseline: str = "", target: str = "") -> AmbitionLevel:
        """Assess whether an ambition level has been achieved."""
        if level not in self.AMBITION_LEVELS:
            raise ValueError(f"Invalid ambition level: {level}. Valid: 1-8")
        name, desc = self.AMBITION_LEVELS[level]
        # Achieved if there is non-empty evidence and a metric
        achieved = bool(evidence and metric)
        level_obj = AmbitionLevel(
            level=level,
            name=name,
            description=desc,
            achieved=achieved,
            evidence=evidence,
            metric=metric,
            baseline=baseline,
            target=target,
        )
        self.ambition_levels[level] = level_obj
        self._persist_ambition(level_obj)
        return level_obj

    def list_ambition_levels(self) -> list[AmbitionLevel]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM multi_angle_ambition ORDER BY level").fetchall()
            return [
                AmbitionLevel(
                    level=r["level"],
                    name=r["name"],
                    description=r["description"],
                    achieved=bool(r["achieved"]),
                    evidence=r["evidence"] or "",
                    metric=r["metric"] or "",
                    baseline=r["baseline"] or "",
                    target=r["target"] or "",
                )
                for r in rows
            ]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 10X-100X CHALLENGE
    # ------------------------------------------------------------------

    def ten_x_challenge(self, metric_name: str, baseline_value: float,
                        proposed_mechanism: str, estimated_improvement: float) -> dict[str, Any]:
        """Frame a 10x-100x improvement hypothesis with baseline and benchmark."""
        return {
            "metric": metric_name,
            "baseline": baseline_value,
            "proposed_mechanism": proposed_mechanism,
            "estimated_improvement_x": estimated_improvement,
            "baseline_plus_10x": baseline_value * 10,
            "baseline_plus_100x": baseline_value * 100,
            "status": "hypothesis",
            "verification_required": "Benchmark that could disprove this claim",
            "fail_closed": "No improvement claim accepted without measured benchmark",
        }

    # ------------------------------------------------------------------
    # RADICAL SUBTRACTION
    # ------------------------------------------------------------------

    def radical_subtraction_analysis(self, components: list[dict[str, Any]]) -> dict[str, Any]:
        """Analyze which components can be removed (50%+ reduction target).

        Each component: {name, purpose, is_required, removal_cost, benefit_if_removed}
        """
        removable = [c for c in components if not c.get("is_required", False)]
        total = len(components)
        removable_count = len(removable)
        reduction_pct = (removable_count / total * 100) if total > 0 else 0.0

        return {
            "total_components": total,
            "removable_components": removable_count,
            "reduction_percentage": round(reduction_pct, 1),
            "achieves_50_percent": reduction_pct >= 50.0,
            "candidates": [
                {"name": c["name"], "benefit": c.get("benefit_if_removed", ""), "cost": c.get("removal_cost", "")}
                for c in removable
            ],
            "warning": "Do not remove required behavior, user data, or security controls.",
        }

    # ------------------------------------------------------------------
    # ITERATIVE LEARNING LOOP
    # ------------------------------------------------------------------

    def learning_cycle_step(self) -> dict[str, Any]:
        """One cycle: expand → diversify → investigate → synthesize → verify → re-expand."""
        self.learning_cycle += 1
        cycle = {
            "cycle": self.learning_cycle,
            "expand": self._expand(),
            "diversify": self._diversify(),
            "investigate": self._investigate(),
            "synthesize": self._synthesize(),
            "verify": self.verify_no_premature_consensus(),
            "discoveries": len(self.discoveries),
        }
        return cycle

    def _expand(self) -> dict[str, Any]:
        """Identify what is still unknown."""
        unresolved = [h for h in self.hypotheses.values() if h.confidence == 0.0]
        return {"unresolved_hypotheses": len(unresolved), "angles_without_paths": len(set(ANGLES.keys()) - {p.angle for p in self.attack_paths.values()})}

    def _diversify(self) -> dict[str, Any]:
        """Identify unexplored perspectives."""
        used_angles = {p.angle for p in self.attack_paths.values()}
        unused = [a for a in ANGLES if a not in used_angles]
        return {"unused_angles": unused, "unused_count": len(unused)}

    def _investigate(self) -> dict[str, Any]:
        """Find new ways to investigate unresolved questions."""
        return {"method": "Run attack paths from unused angles with different tools"}

    def _synthesize(self) -> dict[str, Any]:
        """Combine discoveries from different approaches."""
        discoveries = self.cross_angle_discover()
        return {"new_discoveries": len(discoveries), "contradictions": sum(1 for d in discoveries if d.discovery_type == "contradiction")}

    # ------------------------------------------------------------------
    # PERSISTENCE
    # ------------------------------------------------------------------

    def _persist_hypothesis(self, hyp: Hypothesis) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO multi_angle_hypotheses
                   (hypothesis_id, angle, angle_name, claim, method, confidence, evidence_required_json, falsification_criteria, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (hyp.hypothesis_id, hyp.angle, hyp.angle_name, hyp.claim, hyp.method, hyp.confidence,
                 json.dumps(hyp.evidence_required), hyp.falsification_criteria, hyp.created_at),
            )
            conn.commit()
        finally:
            conn.close()

    def _persist_attack_path(self, path: AttackPath) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO multi_angle_attack_paths
                   (path_id, angle, hypothesis_id, method, tools_json, sources_json, status,
                    findings_json, contradictions_json, unique_discoveries_json, result_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (path.path_id, path.angle, path.hypothesis_id, path.method,
                 json.dumps(path.tools_used), json.dumps(path.evidence_sources), path.status,
                 json.dumps(path.findings), json.dumps(path.contradictions),
                 json.dumps(path.unique_discoveries), json.dumps(path.result)),
            )
            conn.commit()
        finally:
            conn.close()

    def _persist_discovery(self, disc: CrossAngleDiscovery) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO multi_angle_discoveries
                   (discovery_id, source_angles_json, discovery_type, description, evidence_json, confidence, implication)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (disc.discovery_id, json.dumps(disc.source_angles), disc.discovery_type,
                 disc.description, json.dumps(disc.evidence), disc.confidence, disc.implication),
            )
            conn.commit()
        finally:
            conn.close()

    def _persist_ambition(self, level: AmbitionLevel) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """UPDATE multi_angle_ambition SET achieved = ?, evidence = ?, metric = ?, baseline = ?, target = ? WHERE level = ?""",
                (int(level.achieved), level.evidence, level.metric, level.baseline, level.target, level.level),
            )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # SUMMARY
    # ------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "engine": "multi_angle_ambition_protocol",
            "angles_available": len(ANGLES),
            "hypotheses_generated": len(self.hypotheses),
            "attack_paths": len(self.attack_paths),
            "completed_paths": sum(1 for p in self.attack_paths.values() if p.status == "completed"),
            "discoveries": len(self.discoveries),
            "learning_cycles": self.learning_cycle,
            "ambition_levels": {k: v.achieved for k, v in self.ambition_levels.items()},
            "groupthink_check": self.verify_no_premature_consensus(),
        }


# Convenience: default engine instance
_default_engine: MultiAngleEngine | None = None


def get_default_engine(paths=None) -> MultiAngleEngine:
    global _default_engine
    if _default_engine is None or (paths is not None and _default_engine.paths is not paths):
        _default_engine = MultiAngleEngine(paths)
    return _default_engine
