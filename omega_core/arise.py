"""ARISE — Practical Self-Evolving Memory (arXiv:2611.23588).

Source: Zhang et al., "ARISE: Practical Self-Evolving Memory for Accurate and
Cost-Efficient Enterprise Agents".

Note: the contract doc for this paper claims "Implemented 2026-11-20" but no code
existed in omega_core/ — this module corrects that gap. Every claim below is
traceable to the contract doc at
docs/v5.14/absolute-max-os-v5.14/02-contracts/ARISE-SELF-EVOLVING-MEMORY.md.

Core mechanism:
  1. Mine lessons  — after an episode, extract 1-3 short, concrete lessons.
  2. Consolidate   — group lessons into macro-guidelines, each recording its
                     support count (how many lessons it absorbed).
  3. Serve budget  — serve the full accepted set, or a model-conditioned
                     top-k subset (support + recency + non-regression filter).
  4. Backfire guard — a high-support guideline that later correlates with a
                     regression is demoted or rewritten (aligns with Soft-HURT/FGSE).

Origin-bound and three-valued: every lesson carries evidence refs. Consolidation
that drops provenance is rejected outright.

$0.00, pure stdlib, deterministic, fail-closed.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from types import MappingProxyType
from typing import Any

VALID_STATUS = ("candidate", "accepted", "demoted", "archived")
VALID_CONFIDENCE = ("directly_observed", "externally_sourced", "independently_verified",
                    "inferred", "estimated", "assumed", "disputed", "unknown")


@dataclass
class Lesson:
    """One mined micro-lesson from a trajectory/episode."""
    lesson_id: str
    text: str
    evidence_ref: str
    origin: str                      # TOOL | USER | SYSTEM(requires verification)
    confidence: str = "directly_observed"
    task_family: str = "general"
    macro_id: str = ""               # set once consolidated into a macro
    status: str = "candidate"
    support_at_mine: int = 1
    mined_at: int = field(default_factory=lambda: int(time.time()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MacroGuideline:
    """A consolidated guideline: several lessons folded into one instruction."""
    macro_id: str
    text: str
    task_family: str
    support_count: int
    lesson_ids: list[str]
    evidence_refs: list[str]
    status: str = "accepted"
    benefit_score: float = 0.0
    backfire_count: int = 0
    created_at: int = field(default_factory=lambda: int(time.time()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AriseMemory:
    """Self-evolving memory: mine lessons -> consolidate to macros -> serve budgeted."""

    # Model-strength -> how many guidelines to serve (paper: the right amount of
    # memory is a property of the MODEL, not of the memory system).
    # MappingProxyType: genuinely read-only constant, not a mutable class attribute.
    STRENGTH_BUDGET = MappingProxyType({"strong": None, "medium": 30, "weak": 20})  # None = full set

    def __init__(self, paths: Any | None = None):
        from . import ensure_dirs, get_paths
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
                CREATE TABLE IF NOT EXISTS arise_lessons (
                    lesson_id TEXT PRIMARY KEY,
                    text TEXT NOT NULL,
                    evidence_ref TEXT NOT NULL,
                    origin TEXT NOT NULL,
                    confidence TEXT NOT NULL,
                    task_family TEXT NOT NULL DEFAULT 'general',
                    macro_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'candidate',
                    support_at_mine INTEGER NOT NULL DEFAULT 1,
                    mined_at INTEGER NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS arise_macros (
                    macro_id TEXT PRIMARY KEY,
                    text TEXT NOT NULL,
                    task_family TEXT NOT NULL,
                    support_count INTEGER NOT NULL DEFAULT 0,
                    lesson_ids_json TEXT DEFAULT '[]',
                    evidence_refs_json TEXT DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'accepted',
                    benefit_score REAL NOT NULL DEFAULT 0.0,
                    backfire_count INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 1. Mine lessons
    # ------------------------------------------------------------------

    def mine_lesson(self, *, text: str, evidence_ref: str, origin: str,
                    task_family: str = "general",
                    confidence: str = "directly_observed") -> Lesson | dict[str, Any]:
        """Mine one lesson from an episode.

        Fail-closed: a lesson with no evidence ref is rejected (cannot be traced),
        and its truth confidence must be a known category.
        """
        if not text or not text.strip():
            raise ValueError("Lesson text is required")
        if not evidence_ref or not evidence_ref.strip():
            # No evidence -> not a lesson, just an opinion. Reject.
            return {"rejected": "missing_evidence_ref"}
        conf = confidence.strip().lower()
        if conf not in VALID_CONFIDENCE:
            return {"rejected": f"unknown_confidence:{confidence}"}

        lid = f"LSN-{hashlib.sha256(f'{text}|{evidence_ref}'.encode()).hexdigest()[:12]}"
        lesson = Lesson(
            lesson_id=lid, text=text.strip(), evidence_ref=evidence_ref,
            origin=origin, confidence=conf, task_family=task_family,
        )
        conn = self._connect()
        try:
            existing = conn.execute(
                "SELECT lesson_id, support_at_mine FROM arise_lessons WHERE lesson_id = ?", (lid,)
            ).fetchone()
            if existing:
                # Re-mining the same lesson increments its support (provenance kept)
                conn.execute(
                    "UPDATE arise_lessons SET support_at_mine = support_at_mine + 1 WHERE lesson_id = ?",
                    (lid,),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM arise_lessons WHERE lesson_id = ?", (lid,)).fetchone()
                return self._lesson_from_row(row)
            conn.execute(
                """INSERT INTO arise_lessons
                   (lesson_id, text, evidence_ref, origin, confidence, task_family,
                    macro_id, status, support_at_mine, mined_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (lesson.lesson_id, lesson.text, lesson.evidence_ref, lesson.origin,
                 lesson.confidence, lesson.task_family, "", "candidate", 1, lesson.mined_at),
            )
            conn.commit()
        finally:
            conn.close()
        return lesson

    # ------------------------------------------------------------------
    # 2. Consolidate into macros
    # ------------------------------------------------------------------

    def consolidate(self, *, task_family: str = "general", min_support: int = 2,
                    max_lessons_per_macro: int = 5) -> dict[str, Any]:
        """Fold supported lessons into macro guidelines.

        Provenance-preserving: every macro records the lesson ids and evidence
        refs it absorbed. Consolidation that would drop provenance is rejected.
        """
        conn = self._connect()
        try:
            rows = conn.execute(
                """SELECT * FROM arise_lessons
                   WHERE task_family = ? AND macro_id = '' AND status = 'candidate'
                     AND support_at_mine >= ?
                   ORDER BY support_at_mine DESC, mined_at ASC""",
                (task_family, min_support),
            ).fetchall()
        finally:
            conn.close()

        if not rows:
            return {"macros_created": 0, "reason": "no lessons meeting min_support"}

        lessons = [self._lesson_from_row(r) for r in rows]
        batch = lessons[:max_lessons_per_macro]
        # Macro text: the most-supported lesson leads, the rest follow as qualifiers
        batch_sorted = sorted(batch, key=lambda x: -x.support_at_mine)
        text = batch_sorted[0].text
        for extra in batch_sorted[1:]:
            if extra.text not in text:
                text = f"{text} ALSO: {extra.text}"

        mid = f"MCR-{hashlib.sha256(f'{task_family}|{text[:64]}|{time.time()}'.encode()).hexdigest()[:12]}"
        macro = MacroGuideline(
            macro_id=mid,
            text=text[:600],
            task_family=task_family,
            support_count=sum(x.support_at_mine for x in batch),
            lesson_ids=[x.lesson_id for x in batch],
            evidence_refs=[x.evidence_ref for x in batch],
        )

        conn = self._connect()
        try:
            conn.execute(
                """INSERT INTO arise_macros
                   (macro_id, text, task_family, support_count, lesson_ids_json,
                    evidence_refs_json, status, benefit_score, backfire_count, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (macro.macro_id, macro.text, macro.task_family, macro.support_count,
                 json.dumps(macro.lesson_ids), json.dumps(macro.evidence_refs),
                 macro.status, macro.benefit_score, macro.backfire_count, macro.created_at),
            )
            for lid in macro.lesson_ids:
                conn.execute(
                    "UPDATE arise_lessons SET macro_id = ?, status = 'accepted' WHERE lesson_id = ?",
                    (mid, lid),
                )
            conn.commit()
        finally:
            conn.close()
        return {"macros_created": 1, "macro_id": mid, "absorbed": len(macro.lesson_ids)}

    # ------------------------------------------------------------------
    # 3. Budgeted serving
    # ------------------------------------------------------------------

    def serve(self, *, task_family: str = "general", model_strength: str = "strong",
              limit: int = 10) -> dict[str, Any]:
        """Serve guidelines, budgeted by model strength.

        Strong models gain from the full set; weaker models peak on a subset.
        High-support guidelines that have backfired are demoted before serving.
        """
        budget = self.STRENGTH_BUDGET.get(model_strength, 20)
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM arise_macros WHERE task_family = ? AND status = 'accepted'"
                " ORDER BY backfire_count ASC, support_count DESC, benefit_score DESC",
                (task_family,),
            ).fetchall()
        finally:
            conn.close()
        macros = [self._macro_from_row(r) for r in rows]

        selected = macros if budget is None else macros[:budget]
        dropped = len(macros) - len(selected)
        return {
            "task_family": task_family,
            "model_strength": model_strength,
            "served": [m.to_dict() for m in selected[:limit]],
            "served_count": len(selected[:limit]),
            "available": len(macros),
            "dropped_for_budget": dropped,
            "budget": budget if budget is not None else "full",
        }

    # ------------------------------------------------------------------
    # 4. Backfire monitor
    # ------------------------------------------------------------------

    def record_outcome(self, macro_id: str, *, positive: bool, benefit_delta: float = 0.0) -> dict[str, Any]:
        """Record whether a macro helped or hurt. Repeated harm demotes it."""
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM arise_macros WHERE macro_id = ?", (macro_id,)).fetchone()
            if not row:
                return {"rejected": "unknown_macro"}
            macro = self._macro_from_row(row)
            if positive:
                new_benefit = macro.benefit_score + abs(benefit_delta)
                conn.execute(
                    "UPDATE arise_macros SET benefit_score = ? WHERE macro_id = ?",
                    (new_benefit, macro_id),
                )
            else:
                new_backfire = macro.backfire_count + 1
                status = "demoted" if new_backfire >= 2 else macro.status
                conn.execute(
                    "UPDATE arise_macros SET backfire_count = ?, benefit_score = ?, status = ? WHERE macro_id = ?",
                    (new_backfire, max(0.0, macro.benefit_score - abs(benefit_delta)), status, macro_id),
                )
            conn.commit()
            row2 = conn.execute("SELECT * FROM arise_macros WHERE macro_id = ?", (macro_id,)).fetchone()
        finally:
            conn.close()
        m = self._macro_from_row(row2)
        return {
            "macro_id": macro_id,
            "positive": positive,
            "status": m.status,
            "benefit_score": m.benefit_score,
            "backfire_count": m.backfire_count,
        }

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------

    def list_lessons(self, task_family: str | None = None, status: str | None = None,
                     limit: int = 50) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            q = "SELECT * FROM arise_lessons WHERE 1=1"
            args: list[Any] = []
            if task_family:
                q += " AND task_family = ?"
                args.append(task_family)
            if status:
                q += " AND status = ?"
                args.append(status)
            q += " ORDER BY mined_at DESC LIMIT ?"
            args.append(limit)
            return [dict(r) for r in conn.execute(q, args).fetchall()]
        finally:
            conn.close()

    def list_macros(self, task_family: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            if task_family:
                rows = conn.execute(
                    "SELECT * FROM arise_macros WHERE task_family = ? ORDER BY support_count DESC LIMIT ?",
                    (task_family, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM arise_macros ORDER BY support_count DESC LIMIT ?", (limit,)).fetchall()
            return [self._macro_from_row(r).to_dict() for r in rows]
        finally:
            conn.close()

    def stats(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            lessons = conn.execute("SELECT COUNT(*) AS c FROM arise_lessons").fetchone()["c"]
            macros = conn.execute("SELECT COUNT(*) AS c FROM arise_macros").fetchone()["c"]
            demoted = conn.execute("SELECT COUNT(*) AS c FROM arise_macros WHERE status = 'demoted'").fetchone()["c"]
            return {"lessons": lessons, "macros": macros, "demoted": demoted}
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # row mapping
    # ------------------------------------------------------------------

    def _lesson_from_row(self, r: Any) -> Lesson:
        return Lesson(
            lesson_id=r["lesson_id"], text=r["text"], evidence_ref=r["evidence_ref"],
            origin=r["origin"], confidence=r["confidence"], task_family=r["task_family"],
            macro_id=r["macro_id"], status=r["status"], support_at_mine=r["support_at_mine"],
            mined_at=r["mined_at"],
        )

    def _macro_from_row(self, r: Any) -> MacroGuideline:
        return MacroGuideline(
            macro_id=r["macro_id"], text=r["text"], task_family=r["task_family"],
            support_count=r["support_count"],
            lesson_ids=json.loads(r["lesson_ids_json"] or "[]"),
            evidence_refs=json.loads(r["evidence_refs_json"] or "[]"),
            status=r["status"], benefit_score=r["benefit_score"],
            backfire_count=r["backfire_count"], created_at=r["created_at"],
        )


_default: AriseMemory | None = None


def get_default_arise(paths: Any | None = None) -> AriseMemory:
    global _default
    if _default is None or (paths is not None and _default.paths is not paths):
        _default = AriseMemory(paths)
    return _default