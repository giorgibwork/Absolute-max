"""Multi-Agent Memory Inconsistency — Conflict Visibility Protocol (arXiv:2611.22245).

Core finding the paper reports and this module enforces:

  Requiring multi-agent delegation increases retrieval of BOTH sides of a factual
  conflict (50.2% -> 68.7%) yet DECREASES conflict detection by the lead
  (16.2% -> 13.2%). Workers report both claims for only 35.2% of retrieved pairs.
  **Handoffs are the central failure point**: split evidence disappears before
  the joint conclusion.

Protocol enforced here:
  1. Conflict flag at write  — a claim that may contradict existing memory is tagged
     explicitly with source refs for BOTH sides (never collapsed at write time).
  2. Mandatory dual reporting — a worker handoff must carry both conflicting claims
     (or an explicit "only one side found"), never a pre-resolved summary.
  3. Lead conflict check      — before a final conclusion, the lead must run an
     explicit "do these conflict?" step when dual claims are present.
  4. Surfacing over resolution — for debate/high-stakes synthesis the ranked conflict
     set is passed forward rather than pre-resolved.
  5. Evidence-flow audit      — log which claims each worker saw vs what the lead received.

Design invariants:
  - Origin-bound and three-valued: conflicting claims stay Unsupported until a higher
    evidence level resolves them.
  - Complements DISCERN (preserve-at-write keeps both sides) and LEDGER.
  - Watchdog triggers on a missing dual-report or an absent lead conflict check.

Fail-closed:
  - Missing dual-report on a detected conflict pair  -> handoff REJECTED, re-request.
  - Lead concludes without a conflict check while dual claims present -> PARTIAL fidelity + flag.
  - Collapsing a conflict before the lead sees it       -> non-compliant.

$0.00, pure stdlib, deterministic.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ConflictPair:
    """A detected factual conflict: both sides preserved, neither collapsed."""
    conflict_id: str
    claim_a: str
    claim_b: str
    source_a: str
    source_b: str
    verification_a: str
    verification_b: str
    mission_id: str = ""
    status: str = "OPEN"          # OPEN | SURFACED | RESOLVED | UNRESOLVED
    detected_at: int = field(default_factory=lambda: int(time.time()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Handoff:
    """A worker->lead handoff that must carry dual claims."""
    handoff_id: str
    from_agent: str
    to_agent: str
    claims_seen: list[str]
    claims_reported: list[str]
    conflict_pairs: list[str]
    dual_report_complete: bool
    collapsed_before_lead: bool
    ts: int = field(default_factory=lambda: int(time.time()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ConflictVisibilityProtocol:
    """Enforces conflict visibility across multi-agent handoffs."""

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
                CREATE TABLE IF NOT EXISTS conflict_pairs (
                    conflict_id TEXT PRIMARY KEY,
                    claim_a TEXT NOT NULL,
                    claim_b TEXT NOT NULL,
                    source_a TEXT NOT NULL,
                    source_b TEXT NOT NULL,
                    verification_a TEXT NOT NULL DEFAULT '',
                    verification_b TEXT NOT NULL DEFAULT '',
                    mission_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    detected_at INTEGER NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS conflict_handoffs (
                    handoff_id TEXT PRIMARY KEY,
                    from_agent TEXT NOT NULL,
                    to_agent TEXT NOT NULL,
                    claims_seen_json TEXT DEFAULT '[]',
                    claims_reported_json TEXT DEFAULT '[]',
                    conflict_pairs_json TEXT DEFAULT '[]',
                    dual_report_complete INTEGER DEFAULT 0,
                    collapsed_before_lead INTEGER DEFAULT 0,
                    compliant INTEGER DEFAULT 0,
                    reason TEXT DEFAULT '',
                    ts INTEGER NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 1. Conflict flag at write
    # ------------------------------------------------------------------

    def flag_conflict(
        self,
        *,
        claim_a: str,
        claim_b: str,
        source_a: str,
        source_b: str,
        verification_a: str = "",
        verification_b: str = "",
        mission_id: str = "",
    ) -> ConflictPair:
        """Explicitly tag a potential conflict with provenance for BOTH sides.

        Called by a worker (or the write path) when a retrieved claim may
        contradict an existing claim. Both sides are preserved verbatim.
        """
        cid = f"CFL-{hashlib.sha256(f'{claim_a}|{claim_b}'.encode()).hexdigest()[:12]}"
        cp = ConflictPair(
            conflict_id=cid,
            claim_a=claim_a,
            claim_b=claim_b,
            source_a=source_a,
            source_b=source_b,
            verification_a=verification_a,
            verification_b=verification_b,
            mission_id=mission_id,
        )
        conn = self._connect()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO conflict_pairs
                   (conflict_id, claim_a, claim_b, source_a, source_b,
                    verification_a, verification_b, mission_id, status, detected_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (cp.conflict_id, cp.claim_a, cp.claim_b, cp.source_a, cp.source_b,
                 cp.verification_a, cp.verification_b, cp.mission_id, cp.status, cp.detected_at),
            )
            conn.commit()
        finally:
            conn.close()
        return cp

    # ------------------------------------------------------------------
    # 2. Mandatory dual reporting at handoff
    # ------------------------------------------------------------------

    def register_handoff(
        self,
        *,
        from_agent: str,
        to_agent: str,
        claims_seen: list[str],
        claims_reported: list[str],
        conflict_pairs: list[str] | None = None,
    ) -> Handoff:
        """Register a worker->lead handoff and validate dual-report completeness.

        Returns the Handoff with dual_report_complete/collapsed flags and stores a
        compliance verdict. Does NOT raise — compliance is data, not an exception,
        so the lead can decide to re-request.
        """
        conflict_pairs = conflict_pairs or []
        seen = {c.strip() for c in claims_seen if c.strip()}
        reported = {c.strip() for c in claims_reported if c.strip()}

        # A conflict pair is fully dual-reported only if BOTH of its claims are
        # in what the lead actually received.
        missing: list[str] = []
        for cpid in conflict_pairs:
            pair = self.get_conflict(cpid)
            if not pair:
                continue
            for side in (pair["claim_a"], pair["claim_b"]):
                if side.strip() not in reported:
                    missing.append(side)
        dual_complete = not missing

        # Collapsed before lead: the worker saw both sides but reported only one
        collapsed = bool(
            (not dual_complete)
            and missing
            and any(m.strip() in seen for m in missing)
        )

        hid = f"HOF-{hashlib.sha256(f'{from_agent}|{to_agent}|{time.time()}'.encode()).hexdigest()[:12]}"
        h = Handoff(
            handoff_id=hid,
            from_agent=from_agent,
            to_agent=to_agent,
            claims_seen=sorted(seen),
            claims_reported=sorted(reported),
            conflict_pairs=conflict_pairs,
            dual_report_complete=dual_complete,
            collapsed_before_lead=collapsed,
        )

        compliant = dual_complete and not collapsed
        reason = "dual_report_complete" if compliant else (
            f"missing_claims:{len(missing)}" if not dual_complete else "collapsed_before_lead"
        )
        conn = self._connect()
        try:
            conn.execute(
                """INSERT INTO conflict_handoffs
                   (handoff_id, from_agent, to_agent, claims_seen_json, claims_reported_json,
                    conflict_pairs_json, dual_report_complete, collapsed_before_lead, compliant, reason, ts)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (h.handoff_id, from_agent, to_agent,
                 json.dumps(h.claims_seen), json.dumps(h.claims_reported),
                 json.dumps(conflict_pairs), int(dual_complete), int(collapsed),
                 int(compliant), reason, h.ts),
            )
            conn.commit()
        finally:
            conn.close()
        return h

    # ------------------------------------------------------------------
    # 3. Lead conflict check before conclusion
    # ------------------------------------------------------------------

    def lead_conflict_check(self, mission_id: str, conclusion_claims: list[str]) -> dict[str, Any]:
        """The lead's mandatory pre-conclusion step.

        Returns a verdict the lead MUST act on before finalizing:
          proceed          -> no open conflicts, safe to conclude
          surface_required -> open conflicts exist; the ranked set must be surfaced
          blocked          -> a prior handoff was non-compliant; re-request first
        """
        open_conflicts = self.list_conflicts(mission_id=mission_id, status="OPEN")
        bad_handoffs = self._non_compliant_handoffs()

        if bad_handoffs:
            return {
                "verdict": "blocked",
                "reason": f"{len(bad_handoffs)} non-compliant handoff(s) present — re-request dual report",
                "open_conflicts": len(open_conflicts),
                "non_compliant_handoffs": [h["handoff_id"] for h in bad_handoffs],
                "conflicts": open_conflicts,
            }

        if open_conflicts:
            # Surface the ranked set (most-conflicted first) rather than pre-resolving
            ranked = sorted(
                open_conflicts,
                key=lambda c: (c.get("verification_a") != "verified") + (c.get("verification_b") != "verified"),
                reverse=True,
            )
            return {
                "verdict": "surface_required",
                "reason": f"{len(open_conflicts)} open conflict(s) must be surfaced, not collapsed",
                "conflicts": ranked,
                "surfaced_claims": [c["claim_a"] for c in ranked] + [c["claim_b"] for c in ranked],
            }

        return {
            "verdict": "proceed",
            "reason": "no open conflicts — conclusion permitted",
            "conflicts": [],
        }

    # ------------------------------------------------------------------
    # 4/5. queries and audit
    # ------------------------------------------------------------------

    def get_conflict(self, conflict_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM conflict_pairs WHERE conflict_id = ?", (conflict_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def list_conflicts(self, mission_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            q = "SELECT * FROM conflict_pairs WHERE 1=1"
            args: list[Any] = []
            if mission_id:
                q += " AND mission_id = ?"
                args.append(mission_id)
            if status:
                q += " AND status = ?"
                args.append(status)
            q += " ORDER BY detected_at DESC"
            return [dict(r) for r in conn.execute(q, args).fetchall()]
        finally:
            conn.close()

    def resolve_conflict(self, conflict_id: str, status: str = "RESOLVED") -> bool:
        if status not in ("RESOLVED", "UNRESOLVED", "SURFACED"):
            return False
        conn = self._connect()
        try:
            cur = conn.execute("UPDATE conflict_pairs SET status = ? WHERE conflict_id = ?", (status, conflict_id))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def _non_compliant_handoffs(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM conflict_handoffs WHERE compliant = 0 ORDER BY ts DESC LIMIT 20"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def handoff_stats(self) -> dict[str, Any]:
        """Evidence-flow audit: how often do handoffs lose a side of a conflict?"""
        conn = self._connect()
        try:
            total = conn.execute("SELECT COUNT(*) AS c FROM conflict_handoffs").fetchone()["c"]
            compliant = conn.execute("SELECT COUNT(*) AS c FROM conflict_handoffs WHERE compliant = 1").fetchone()["c"]
            collapsed = conn.execute("SELECT COUNT(*) AS c FROM conflict_handoffs WHERE collapsed_before_lead = 1").fetchone()["c"]
            open_c = conn.execute("SELECT COUNT(*) AS c FROM conflict_pairs WHERE status = 'OPEN'").fetchone()["c"]
            return {
                "handoffs_total": total,
                "handoffs_compliant": compliant,
                "compliant_rate": round(compliant / total, 3) if total else 0.0,
                "collapsed_before_lead": collapsed,
                "open_conflicts": open_c,
            }
        finally:
            conn.close()


# Module-level singleton
_default: ConflictVisibilityProtocol | None = None


def get_default_protocol(paths: Any | None = None) -> ConflictVisibilityProtocol:
    global _default
    if _default is None or (paths is not None and _default.paths is not paths):
        _default = ConflictVisibilityProtocol(paths)
    return _default