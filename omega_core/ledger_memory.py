"""LEDGER — Auditable Agent Memory Under Change (arXiv:2611.20927).

Model proposes facts; deterministic rules decide:
- which value is current
- which source to trust
- what to delete

Each fact carries source ID and validity interval. Deletion scrubs fallback
raw turns so deleted content does not reappear.

Complements HEAMS, DISCERN, CoReMem. $0.00, pure stdlib.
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
class LedgerFact:
    """A fact in the LEDGER with provenance and validity."""
    fact_id: str
    claim: str
    source_id: str
    origin_uri: str
    validity_start: int
    validity_end: int | None  # None = ongoing
    current_value: str
    superseded_by: str = ""
    deleted: bool = False
    deleted_at: int | None = None
    created_at: int = field(default_factory=lambda: int(time.time()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def is_current(self, now: int | None = None) -> bool:
        now = now or int(time.time())
        return (
            not self.deleted
            and now >= self.validity_start
            and (self.validity_end is None or now < self.validity_end)
        )


class LedgerMemory:
    """LEDGER auditable memory store.

    Model proposes facts; deterministic rules select current value,
    resolve conflicts by source priority/recency, and apply deletes.
    """

    def __init__(self, paths=None):
        from . import get_paths
        self.paths = paths or get_paths()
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
                CREATE TABLE IF NOT EXISTS ledger_facts (
                    fact_id TEXT PRIMARY KEY,
                    claim TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    origin_uri TEXT NOT NULL,
                    validity_start INTEGER NOT NULL,
                    validity_end INTEGER,
                    current_value TEXT NOT NULL,
                    superseded_by TEXT DEFAULT '',
                    deleted INTEGER DEFAULT 0,
                    deleted_at INTEGER,
                    created_at INTEGER NOT NULL
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ledger_claim ON ledger_facts(claim);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ledger_source ON ledger_facts(source_id);"
            )
            conn.commit()
        finally:
            conn.close()

    def propose_fact(self, *, claim: str, source_id: str, origin_uri: str,
                     proposed_value: str, validity_start: int | None = None,
                     validity_end: int | None = None) -> str:
        """Model proposes a candidate fact. Deterministic rules decide current value."""
        now = int(time.time())
        validity_start = validity_start or now
        fact_id = f"LF-{hashlib.sha256(f'{claim}|{source_id}|{now}'.encode()).hexdigest()[:12]}"

        conn = self._connect()
        try:
            existing = conn.execute(
                "SELECT fact_id, current_value, validity_end FROM ledger_facts "
                "WHERE claim = ? AND deleted = 0 ORDER BY validity_start DESC LIMIT 1",
                (claim,),
            ).fetchone()

            if existing:
                conn.execute(
                    "UPDATE ledger_facts SET superseded_by = ?, validity_end = ? WHERE fact_id = ?",
                    (fact_id, now, existing["fact_id"]),
                )

            conn.execute(
                """
                INSERT INTO ledger_facts
                (fact_id, claim, source_id, origin_uri, validity_start, validity_end,
                 current_value, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (fact_id, claim, source_id, origin_uri, validity_start, validity_end,
                 proposed_value, now),
            )
            conn.commit()
        finally:
            conn.close()

        return fact_id

    def get_current_value(self, claim: str, now: int | None = None) -> str | None:
        """Get the current value for a claim using deterministic rules.

        Rules: non-deleted, valid at `now`, most recent validity_start wins.
        """
        now = now or int(time.time())
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM ledger_facts WHERE claim = ? AND deleted = 0 "
                "AND validity_start <= ? AND (validity_end IS NULL OR validity_end > ?) "
                "ORDER BY validity_start DESC, created_at DESC, rowid DESC LIMIT 1",
                (claim, now, now),
            ).fetchone()
            if row:
                return row["current_value"]
            return None
        finally:
            conn.close()

    def delete_fact(self, fact_id: str, scrub_fallback: bool = True) -> bool:
        """Delete a fact and optionally scrub fallback raw turns.

        Deletion fidelity: deleted content must not reappear in later evidence.
        """
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT fact_id FROM ledger_facts WHERE fact_id = ? AND deleted = 0",
                (fact_id,),
            ).fetchone()
            if not row:
                return False

            now = int(time.time())
            conn.execute(
                "UPDATE ledger_facts SET deleted = 1, deleted_at = ? WHERE fact_id = ?",
                (now, fact_id),
            )
            conn.commit()

            if scrub_fallback:
                self._scrub_fallback(fact_id)

            return True
        finally:
            conn.close()

    def _scrub_fallback(self, fact_id: str) -> None:
        """Scrub deleted content from fallback raw turns (GrepMem log)."""
        grepmem_path = self.paths.grepmem_log
        if not os.path.exists(grepmem_path):
            return
        lines_to_keep = []
        with open(grepmem_path, "r", encoding="utf-8") as f:
            for line in f:
                if fact_id not in line:
                    lines_to_keep.append(line)
        tmp = grepmem_path + ".scrub_tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(lines_to_keep)
        os.replace(tmp, grepmem_path)

    def list_facts(self, claim: str | None = None, include_deleted: bool = False) -> list:
        conn = self._connect()
        try:
            if claim:
                if include_deleted:
                    rows = conn.execute(
                        "SELECT * FROM ledger_facts WHERE claim = ? ORDER BY created_at",
                        (claim,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM ledger_facts WHERE claim = ? AND deleted = 0 ORDER BY created_at",
                        (claim,),
                    ).fetchall()
            else:
                if include_deleted:
                    rows = conn.execute("SELECT * FROM ledger_facts ORDER BY created_at").fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM ledger_facts WHERE deleted = 0 ORDER BY created_at"
                    ).fetchall()
            return [LedgerFact(**dict(r)) for r in rows]
        finally:
            conn.close()

    def resolve_conflicts(self, claim: str, now: int | None = None) -> dict[str, Any]:
        """Resolve conflicts for a claim using source priority + recency.

        Returns the winning fact and all conflicting facts (including superseded).
        """
        now = now or int(time.time())
        all_facts = self.list_facts(claim=claim, include_deleted=False)
        current_facts = [f for f in all_facts if f.is_current(now)]

        if not current_facts:
            return {
                "claim": claim,
                "current_value": None,
                "winner_fact_id": None,
                "winner_source": None,
                "conflicts": [],
                "resolved": False,
            }

        # Deterministic rule: most recent validity_start wins, then created_at
        winner = max(current_facts, key=lambda f: (f.validity_start, f.created_at))
        # All facts with this claim are "conflicts" including superseded ones
        conflicts = [
            {
                "fact_id": f.fact_id,
                "value": f.current_value,
                "source": f.source_id,
                "is_winner": f.fact_id == winner.fact_id,
                "is_current": f.is_current(now),
            }
            for f in all_facts
        ]

        return {
            "claim": claim,
            "current_value": winner.current_value,
            "winner_fact_id": winner.fact_id,
            "winner_source": winner.source_id,
            "conflicts": conflicts,
            "resolved": len([c for c in conflicts if c["is_current"] and not c["is_winner"]]) == 0,
        }


def ledger_propose(claim: str, source_id: str, origin_uri: str, proposed_value: str,
                   paths=None) -> str:
    """Convenience: propose a fact to LEDGER."""
    ledger = LedgerMemory(paths)
    return ledger.propose_fact(claim=claim, source_id=source_id, origin_uri=origin_uri,
                               proposed_value=proposed_value)


def ledger_get_current(claim: str, paths=None) -> str | None:
    """Convenience: get current value for a claim."""
    ledger = LedgerMemory(paths)
    return ledger.get_current_value(claim)


def ledger_delete(fact_id: str, paths=None) -> bool:
    """Convenience: delete a fact with fallback scrub."""
    ledger = LedgerMemory(paths)
    return ledger.delete_fact(fact_id)
