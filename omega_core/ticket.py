"""Ticket and Tool Projection — v5.4 (TICKET-AND-TOOLS.md).

Mandatory ticket shape for non-trivial work:
  TICKET:
    goal: <one sentence>
    success: <observable check>
    fail: <hard stop conditions>
    max_turns: <N>
    tool_class: NONE | READ | EDIT | SHELL | NET | DEVICE
    risk: T0 | T1 | T2 | T3
    model_tier: light | standard | heavy

No ticket → no high-impact tools. Default session state: NONE.

Truth categories (memory / claims):
  directly_observed | externally_sourced | independently_verified | inferred |
  estimated | assumed | disputed | stale | unknown
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from typing import Any


VALID_TOOL_CLASSES = ("NONE", "READ", "EDIT", "SHELL", "NET", "DEVICE")
VALID_RISK_TIERS = ("T0", "T1", "T2", "T3")
VALID_MODEL_TIERS = ("light", "standard", "heavy")
VALID_STATES = ("Draft", "Reviewed", "Verified", "Blocked", "Rejected")
VALID_TRUTH_CATEGORIES = (
    "directly_observed",
    "externally_sourced",
    "independently_verified",
    "inferred",
    "estimated",
    "assumed",
    "disputed",
    "stale",
    "unknown",
)

# Tool class → minimum capability ring required
TOOL_CLASS_MIN_RING = {
    "NONE": 0,      # R0_READONLY — reason only
    "READ": 0,      # R0_READONLY — read within workspace
    "EDIT": 2,      # R2_WORKSPACE — write/patch in scope
    "SHELL": 2,     # R2_WORKSPACE — bounded shell
    "NET": 2,       # R2_WORKSPACE — fetch/search
    "DEVICE": 3,    # R3_EXTERNAL_APPROVED — phone UI/accessibility
}

# Tool class → allowed action classes in kernel
TOOL_CLASS_ACTIONS = {
    "NONE": set(),
    "READ": {"read_file", "list", "search", "grep", "status", "ping", "view_file"},
    "EDIT": {"write_file", "edit_file", "replace_file_content"},
    "SHELL": {"run_command", "bash", "sh"},
    "NET": {"fetch_url", "search_web", "crawl"},
    "DEVICE": {"ui_tap", "ui_text", "accessibility"},
}


@dataclass
class Ticket:
    goal: str
    success: str
    fail: str
    max_turns: int
    tool_class: str = "NONE"
    risk: str = "T0"
    model_tier: str = "light"
    deliverables: list[str] = field(default_factory=list)
    acceptance_criteria: list[str] = field(default_factory=list)
    scope: list[str] = field(default_factory=list)
    exclusions: list[str] = field(default_factory=list)
    state: str = "Draft"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    ticket_id: str = ""

    def __post_init__(self):
        if not self.ticket_id:
            raw = f"{self.goal}|{self.created_at}"
            self.ticket_id = f"TKT-{hashlib.sha256(raw.encode()).hexdigest()[:12]}"
        self._validate()

    def _validate(self) -> None:
        if not self.goal or len(self.goal) > 200:
            raise ValueError("goal must be 1-200 chars")
        if not self.success:
            raise ValueError("success (observable check) is required")
        if not self.fail:
            raise ValueError("fail (hard stop conditions) is required")
        if self.max_turns < 1 or self.max_turns > 1000:
            raise ValueError("max_turns must be 1-1000")
        if self.tool_class not in VALID_TOOL_CLASSES:
            raise ValueError(f"tool_class must be one of {VALID_TOOL_CLASSES}")
        if self.risk not in VALID_RISK_TIERS:
            raise ValueError(f"risk must be one of {VALID_RISK_TIERS}")
        if self.model_tier not in VALID_MODEL_TIERS:
            raise ValueError(f"model_tier must be one of {VALID_MODEL_TIERS}")
        if self.state not in VALID_STATES:
            raise ValueError(f"state must be one of {VALID_STATES}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Ticket":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    def requires_approval(self) -> bool:
        """High-risk or DEVICE tool class requires explicit approval."""
        return self.risk in ("T2", "T3") or self.tool_class == "DEVICE"

    def min_ring(self) -> int:
        return TOOL_CLASS_MIN_RING.get(self.tool_class, 0)


class TicketRegistry:
    """Persistent ticket store in missions.db."""

    def __init__(self, paths):
        from . import ensure_dirs
        from . import OmegaPaths
        self.paths = paths
        ensure_dirs(paths)
        self._init_table()

    def _connect(self):
        import sqlite3
        conn = sqlite3.connect(self.paths.missions_db, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_table(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tickets (
                    ticket_id TEXT PRIMARY KEY,
                    goal TEXT NOT NULL,
                    success TEXT NOT NULL,
                    fail TEXT NOT NULL,
                    max_turns INTEGER NOT NULL,
                    tool_class TEXT NOT NULL,
                    risk TEXT NOT NULL,
                    model_tier TEXT NOT NULL,
                    state TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    deliverables_json TEXT DEFAULT '[]',
                    acceptance_criteria_json TEXT DEFAULT '[]',
                    scope_json TEXT DEFAULT '[]',
                    exclusions_json TEXT DEFAULT '[]'
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    def create(self, ticket: Ticket) -> str:
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO tickets
                (ticket_id, goal, success, fail, max_turns, tool_class, risk, model_tier,
                 state, created_at, updated_at, deliverables_json, acceptance_criteria_json,
                 scope_json, exclusions_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ticket.ticket_id, ticket.goal, ticket.success, ticket.fail,
                    ticket.max_turns, ticket.tool_class, ticket.risk, ticket.model_tier,
                    ticket.state, ticket.created_at, ticket.updated_at,
                    json.dumps(ticket.deliverables), json.dumps(ticket.acceptance_criteria),
                    json.dumps(ticket.scope), json.dumps(ticket.exclusions),
                ),
            )
            conn.commit()
            return ticket.ticket_id
        finally:
            conn.close()

    def get(self, ticket_id: str) -> Ticket | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM tickets WHERE ticket_id = ?", (ticket_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            for field in ("deliverables", "acceptance_criteria", "scope", "exclusions"):
                d[field] = json.loads(d.get(field, "[]"))
            return Ticket.from_dict(d)
        finally:
            conn.close()

    def list_all(self, state: str | None = None) -> list[Ticket]:
        conn = self._connect()
        try:
            if state:
                rows = conn.execute("SELECT * FROM tickets WHERE state = ? ORDER BY created_at DESC", (state,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM tickets ORDER BY created_at DESC").fetchall()
            out = []
            for row in rows:
                d = dict(row)
                for field in ("deliverables", "acceptance_criteria", "scope", "exclusions"):
                    d[field] = json.loads(d.get(field, "[]"))
                out.append(Ticket.from_dict(d))
            return out
        finally:
            conn.close()

    def update_state(self, ticket_id: str, state: str) -> bool:
        if state not in VALID_STATES:
            return False
        conn = self._connect()
        try:
            cur = conn.execute(
                "UPDATE tickets SET state = ?, updated_at = ? WHERE ticket_id = ?",
                (state, time.time(), ticket_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def check_tool_class_allowed(ticket: Ticket | None, tool_name: str, caller_ring: int = 0) -> tuple[bool, str]:
    """Check if a tool call is allowed under the current ticket's tool class and ring.

    Returns (allowed, reason).
    """
    if ticket is None:
        # No ticket → only NONE-class tools (read-only inspection)
        read_only = {"read_file", "list", "search", "grep", "status", "ping", "view_file", "omega_status", "omega_dashboard"}
        if tool_name in read_only:
            return True, "No ticket: read-only inspection allowed"
        return False, "No ticket: high-impact tool requires a ticket (TICKET-AND-TOOLS v5.4)"

    tc = ticket.tool_class
    allowed_actions = TOOL_CLASS_ACTIONS.get(tc, set())
    if tool_name not in allowed_actions:
        return False, f"Tool '{tool_name}' not in tool class {tc} (allowed: {sorted(allowed_actions)})"

    min_ring = ticket.min_ring()
    if caller_ring < min_ring:
        return False, f"Weakest-Agent gate: {tool_name} requires ring {min_ring}, caller has {caller_ring}"

    if ticket.requires_approval() and ticket.state != "Verified":
        return False, f"Ticket {ticket.ticket_id} requires approval (state={ticket.state}, risk={ticket.risk})"

    return True, f"Tool '{tool_name}' allowed under ticket {ticket.ticket_id} (class={tc}, ring={min_ring})"


def truth_category(value: str) -> str:
    """Validate and normalize a truth category."""
    v = value.strip().lower()
    if v not in VALID_TRUTH_CATEGORIES:
        return "unknown"
    return v


def ticket_to_text(ticket: Ticket) -> str:
    """Render ticket in the mandatory TICKET shape text format."""
    lines = [
        "TICKET:",
        f"  goal: {ticket.goal}",
        f"  success: {ticket.success}",
        f"  fail: {ticket.fail}",
        f"  max_turns: {ticket.max_turns}",
        f"  tool_class: {ticket.tool_class}",
        f"  risk: {ticket.risk}",
        f"  model_tier: {ticket.model_tier}",
    ]
    if ticket.deliverables:
        lines.append(f"  deliverables: {', '.join(ticket.deliverables)}")
    if ticket.acceptance_criteria:
        lines.append(f"  acceptance_criteria: {', '.join(ticket.acceptance_criteria)}")
    if ticket.scope:
        lines.append(f"  scope: {', '.join(ticket.scope)}")
    if ticket.exclusions:
        lines.append(f"  exclusions: {', '.join(ticket.exclusions)}")
    lines.append(f"  state: {ticket.state}")
    return "\n".join(lines)


def parse_ticket_text(text: str) -> Ticket:
    """Parse a TICKET-shaped text block into a Ticket object."""
    fields = {}
    for line in text.split("\n"):
        line = line.strip()
        if line.startswith("TICKET:") or not line:
            continue
        if ":" in line:
            key, _, val = line.partition(":")
            key = key.strip()
            val = val.strip()
            if key in ("deliverables", "acceptance_criteria", "scope", "exclusions"):
                fields[key] = [x.strip() for x in val.split(",") if x.strip()]
            elif key == "max_turns":
                fields[key] = int(val)
            else:
                fields[key] = val
    return Ticket(**fields)
