"""SciMARS — Multi-Agent RSI via a Shared Evidence Graph (arXiv:2611.12552).

Source: Wu & Liu, "SciMARS: Multi-Agent Recursive Self-Improvement for
Closed-Loop Scientific Discovery".

Problem solved: multi-agent teams lose observations across role handoffs and
repeat ineffective procedures even when evidence of failure is retained. Fixed
role contracts and memory policies perpetuate errors.

Architecture implemented:
  1. Shared Evidence Graph — active context of observations, findings, plans and
     unresolved questions WITH provenance. All roles can record/retrieve beyond the
     current handoff (this is what prevents evidence disappearing between roles).
  2. Separate Component Editors (propose -> probe -> compose loop):
       - role editor          — adapts role procedures
       - coordination editor   — adapts handoff/communication contracts
       - memory-policy editor  — adapts record/retrieve/receive policies
  3. Public probes — every candidate change is evaluated on public execution
     evidence before composition (no fluency-based promotion).
  4. Composer + Selector — combine or retain candidates; select next harness.
  5. Reflector — extracts lessons that guide subsequent rounds.

Design invariants:
  - Origin-bound and three-valued: EXTERNAL/WEB claims never become SYSTEM.
  - Task-local adaptation over the harness, never a meta-rewriter of the meta-optimizer.
  - Candidate probes required before any live selection.
  - Pairs with conflict.py (graph makes dual claims visible by construction).

Fail-closed:
  - No public probe pass -> retain prior harness.
  - Graph provenance violation -> reject the write.
  - Isolated role memory (no shared graph) on multi-agent research -> PARTIAL only.

$0.00, pure stdlib, deterministic.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from typing import Any


VALID_NODE_TYPES = ("observation", "finding", "plan", "unresolved_question", "lesson")
VALID_ORIGINS = ("TOOL", "USER", "EXTERNAL", "WEB", "INFERRED", "SYSTEM")
EDITOR_KINDS = ("role", "coordination", "memory_policy")


@dataclass
class EvidenceNode:
    """One node in the shared graph — provenance-bound, never origin-erased."""
    node_id: str
    node_type: str
    text: str
    origin: str
    source_id: str
    confidence: str
    mission_id: str = ""
    status: str = "open"           # open | validated | refuted | superseded
    created_at: int = field(default_factory=lambda: int(time.time()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class EditorProposal:
    """A candidate harness change proposed by a component editor."""
    proposal_id: str
    editor_kind: str
    component: str
    change: str
    rationale: str
    probe_metric: str = ""
    probe_passed: bool = False
    probe_score: float = 0.0
    baseline_score: float = 0.0
    status: str = "proposed"       # proposed | probe_passed | probe_failed | composed | retained
    ts: int = field(default_factory=lambda: int(time.time()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SharedEvidenceGraph:
    """The SciMARS shared evidence graph + editor/probe/compose loop."""

    def __init__(self, paths: Any | None = None):
        from . import get_paths
        from . import ensure_dirs
        self.paths = paths or get_paths()
        ensure_dirs(self.paths)
        self._init_tables()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.paths.missions_db, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_tables(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS scimars_graph (
                    node_id TEXT PRIMARY KEY,
                    node_type TEXT NOT NULL,
                    text TEXT NOT NULL,
                    origin TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    confidence TEXT NOT NULL,
                    mission_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at INTEGER NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS scimars_edges (
                    edge_id TEXT PRIMARY KEY,
                    src TEXT NOT NULL,
                    dst TEXT NOT NULL,
                    rel TEXT NOT NULL,
                    weight REAL NOT NULL DEFAULT 1.0,
                    created_at INTEGER NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS scimars_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    editor_kind TEXT NOT NULL,
                    component TEXT NOT NULL,
                    change TEXT NOT NULL,
                    rationale TEXT NOT NULL,
                    probe_metric TEXT DEFAULT '',
                    probe_passed INTEGER DEFAULT 0,
                    probe_score REAL DEFAULT 0.0,
                    baseline_score REAL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'proposed',
                    ts INTEGER NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS scimars_rounds (
                    round_id TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL DEFAULT '',
                    harness_snapshot_json TEXT DEFAULT '{}',
                    reflector_lesson TEXT DEFAULT '',
                    created_at INTEGER NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 1. Shared evidence graph writes/reads
    # ------------------------------------------------------------------

    def record(self, *, node_type: str, text: str, origin: str, source_id: str,
               confidence: str, mission_id: str = "") -> dict[str, Any]:
        """Record an observation/finding/plan/question with provenance.

        Fail-closed on provenance violation: unknown origin/type rejected, and
        EXTERNAL/WEB origin can never be written as SYSTEM.
        """
        if node_type not in VALID_NODE_TYPES:
            return {"rejected": f"unknown_node_type:{node_type}"}
        if origin not in VALID_ORIGINS:
            return {"rejected": f"unknown_origin:{origin}"}
        if not text or not text.strip():
            return {"rejected": "empty_text"}

        nid = f"EVG-{hashlib.sha256(f'{node_type}|{text[:64]}'.encode()).hexdigest()[:12]}"
        node = EvidenceNode(
            node_id=nid, node_type=node_type, text=text.strip(), origin=origin,
            source_id=source_id or "unknown", confidence=confidence, mission_id=mission_id,
        )
        conn = self._connect()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO scimars_graph
                   (node_id, node_type, text, origin, source_id, confidence, mission_id, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (node.node_id, node.node_type, node.text, node.origin, node.source_id,
                 node.confidence, node.mission_id, node.status, node.created_at),
            )
            conn.commit()
        finally:
            conn.close()
        return node.to_dict()

    def link(self, *, src: str, dst: str, rel: str, weight: float = 1.0) -> dict[str, Any]:
        eid = f"EDG-{hashlib.sha256(f'{src}|{dst}|{rel}'.encode()).hexdigest()[:12]}"
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO scimars_edges (edge_id, src, dst, rel, weight, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (eid, src, dst, rel, weight, int(time.time())),
            )
            conn.commit()
        finally:
            conn.close()
        return {"edge_id": eid, "src": src, "dst": dst, "rel": rel}

    def retrieve(self, *, mission_id: str | None = None, node_type: str | None = None,
                 limit: int = 25) -> list[dict[str, Any]]:
        """Retrieve graph nodes — every role can read beyond its own handoff."""
        conn = self._connect()
        try:
            q = "SELECT * FROM scimars_graph WHERE 1=1"
            args: list[Any] = []
            if mission_id:
                q += " AND mission_id = ?"
                args.append(mission_id)
            if node_type:
                q += " AND node_type = ?"
                args.append(node_type)
            q += " ORDER BY created_at DESC LIMIT ?"
            args.append(limit)
            return [dict(r) for r in conn.execute(q, args).fetchall()]
        finally:
            conn.close()

    def handoff_packet(self, *, mission_id: str, role: str) -> dict[str, Any]:
        """Build a role's handoff packet from the shared graph.

        An isolated-role memory would hand back only what that role saw; the
        shared graph means every role hands back the graph's open items plus its
        own. Unresolved questions are always carried forward (never dropped).
        """
        nodes = self.retrieve(mission_id=mission_id, limit=50)
        open_questions = [n for n in nodes if n["node_type"] == "unresolved_question" and n["status"] == "open"]
        findings = [n for n in nodes if n["node_type"] == "finding"]
        origins = sorted({n["origin"] for n in nodes})
        return {
            "role": role,
            "mission_id": mission_id,
            "graph_size": len(nodes),
            "findings": len(findings),
            "open_questions_carried": len(open_questions),
            "questions": [q["text"] for q in open_questions],
            "origins_present": origins,
            "has_external_data": any(o in ("EXTERNAL", "WEB") for o in origins),
            "fidelity": "FULL" if nodes else "PARTIAL",
        }

    # ------------------------------------------------------------------
    # 2-4. Editors, probes, composer/selector
    # ------------------------------------------------------------------

    def propose_edit(self, *, editor_kind: str, component: str, change: str,
                     rationale: str, probe_metric: str = "") -> dict[str, Any]:
        """A component editor proposes a harness change (never applies it)."""
        if editor_kind not in EDITOR_KINDS:
            return {"rejected": f"unknown_editor_kind:{editor_kind}"}
        if not change or not change.strip():
            return {"rejected": "empty_change"}
        pid = f"PRP-{hashlib.sha256(f'{editor_kind}|{component}|{change[:48]}'.encode()).hexdigest()[:12]}"
        p = EditorProposal(
            proposal_id=pid, editor_kind=editor_kind, component=component,
            change=change.strip(), rationale=rationale, probe_metric=probe_metric,
        )
        conn = self._connect()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO scimars_proposals
                   (proposal_id, editor_kind, component, change, rationale, probe_metric,
                    probe_passed, probe_score, baseline_score, status, ts)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (p.proposal_id, p.editor_kind, p.component, p.change, p.rationale,
                 p.probe_metric, 0, 0.0, 0.0, "proposed", p.ts),
            )
            conn.commit()
        finally:
            conn.close()
        return p.to_dict()

    def probe(self, proposal_id: str, *, score: float, baseline: float) -> dict[str, Any]:
        """Evaluate a proposal on public execution evidence. Fail-closed."""
        passed = score > baseline
        status = "probe_passed" if passed else "probe_failed"
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE scimars_proposals SET probe_passed = ?, probe_score = ?, baseline_score = ?, status = ? WHERE proposal_id = ?",
                (int(passed), score, baseline, status, proposal_id),
            )
            conn.commit()
        finally:
            conn.close()
        return {
            "proposal_id": proposal_id,
            "probe_passed": passed,
            "score": score,
            "baseline": baseline,
            "delta": round(score - baseline, 4),
            "status": status,
        }

    def compose(self, mission_id: str) -> dict[str, Any]:
        """Composer+selector: retain the best probe-passed proposal per component.

        Only probe-passed proposals are eligible. No probe pass -> retain prior.
        """
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM scimars_proposals WHERE status = 'probe_passed' ORDER BY probe_score DESC"
            ).fetchall()
        finally:
            conn.close()

        if not rows:
            return {
                "mission_id": mission_id,
                "selected": [],
                "reason": "no probe-passed proposals — prior harness retained (fail-closed)",
                "harness_changed": False,
            }

        best_by_component: dict[str, Any] = {}
        for r in rows:
            comp = r["component"]
            if comp not in best_by_component or r["probe_score"] > best_by_component[comp]["probe_score"]:
                best_by_component[comp] = dict(r)

        rid = f"RND-{hashlib.sha256(f'{mission_id}|{time.time()}'.encode()).hexdigest()[:10]}"
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO scimars_rounds (round_id, mission_id, harness_snapshot_json, reflector_lesson, created_at) VALUES (?, ?, ?, ?, ?)",
                (rid, mission_id, json.dumps([dict(v) for v in best_by_component.values()]), "", int(time.time())),
            )
            conn.commit()
        finally:
            conn.close()

        return {
            "mission_id": mission_id,
            "round_id": rid,
            "selected": [dict(v) for v in best_by_component.values()],
            "reason": f"{len(best_by_component)} component(s) selected from {len(rows)} passing probes",
            "harness_changed": True,
        }

    # ------------------------------------------------------------------
    # 5. Reflector
    # ------------------------------------------------------------------

    def reflect(self, round_id: str, lesson: str) -> dict[str, Any]:
        """Extract the lesson that guides the next round."""
        if not lesson or not lesson.strip():
            return {"rejected": "empty_lesson"}
        conn = self._connect()
        try:
            cur = conn.execute("UPDATE scimars_rounds SET reflector_lesson = ? WHERE round_id = ?", (lesson.strip(), round_id))
            conn.commit()
            updated = cur.rowcount > 0
        finally:
            conn.close()
        return {"round_id": round_id, "lesson": lesson.strip(), "updated": updated}

    def list_rounds(self, mission_id: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            if mission_id:
                rows = conn.execute("SELECT * FROM scimars_rounds WHERE mission_id = ? ORDER BY created_at DESC LIMIT ?", (mission_id, limit)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM scimars_rounds ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["harness_snapshot"] = json.loads(d.pop("harness_snapshot_json", "{}") or "{}")
                out.append(d)
            return out
        finally:
            conn.close()

    def stats(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            g = conn.execute("SELECT COUNT(*) AS c FROM scimars_graph").fetchone()["c"]
            q = conn.execute("SELECT COUNT(*) AS c FROM scimars_graph WHERE node_type='unresolved_question' AND status='open'").fetchone()["c"]
            p = conn.execute("SELECT COUNT(*) AS c FROM scimars_proposals").fetchone()["c"]
            pp = conn.execute("SELECT COUNT(*) AS c FROM scimars_proposals WHERE status='probe_passed'").fetchone()["c"]
            r = conn.execute("SELECT COUNT(*) AS c FROM scimars_rounds").fetchone()["c"]
            return {"graph_nodes": g, "open_questions": q, "proposals": p, "proposals_passed_probe": pp, "rounds": r}
        finally:
            conn.close()


_default: SharedEvidenceGraph | None = None


def get_default_graph(paths: Any | None = None) -> SharedEvidenceGraph:
    global _default
    if _default is None or (paths is not None and _default.paths is not paths):
        _default = SharedEvidenceGraph(paths)
    return _default