#!/usr/bin/env python3
"""mission_queue — canonical-DB projection for every want (SINGLE scheduler).

All queue mutations commit atomically to canonical `missions.db` via
`omega_core.mission.MissionKernel` (single scheduler — zero competing JSON queue!).
The JSON file at `QUEUE` (`missions.json`) is strictly an atomic read-only
projection updated after every canonical DB commit for legacy readers and cards.

Trust tiers (OMEGA rule: never ask a Tier-0 question, never silently do a Tier-1 action):
  0 = run unattended (research, drafts, workspace file ops incl. deletions)
  1 = one-tap approval (messages, money, merges to main, anything outward)
  2 = always ask
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from typing import Any

_EXO_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_EXO_DIR)
for _p in (_EXO_DIR, _REPO_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _io_safety  # noqa: E402
from omega_core import get_paths  # noqa: E402
from omega_core.mission import MissionKernel  # noqa: E402

_DEFAULT_QUEUE = os.path.expanduser("~/.antigem/omega/queue/missions.json")
QUEUE = os.environ.get("OMEGA_QUEUE", _DEFAULT_QUEUE)
ACTION_MD = os.environ.get(
    "OMEGA_ACTION_QUEUE", os.path.expanduser("~/Inbox/ACTION_QUEUE.md")
)
VALID_STATUS = ("queued", "in_progress", "delivered", "escalated", "rejected")
TIER_NAMES = {0: "TIER-0 unattended", 1: "TIER-1 one-tap", 2: "TIER-2 always-ask"}
IS_PROJECTION = True


def _kernel() -> MissionKernel:
    """Resolve the canonical MissionKernel backing the active QUEUE path."""
    explicit_db = os.environ.get("OMEGA_MISSIONS_DB")
    if explicit_db:
        base_dir = os.path.dirname(os.path.abspath(explicit_db))
        paths = get_paths(omega_home=base_dir)
        return MissionKernel(paths=paths)
    active_q = os.path.abspath(QUEUE)
    if active_q == os.path.abspath(_DEFAULT_QUEUE):
        return MissionKernel(paths=get_paths())
    # Isolated queue path (e.g. tests patching QUEUE or OMEGA_QUEUE):
    # keep canonical missions.db adjacent so tests stay 100% isolated.
    q_dir = os.path.dirname(active_q)
    return MissionKernel(paths=get_paths(omega_home=q_dir))


def queue_db_path() -> str:
    """Return path to the canonical SQLite missions.db backing this projection."""
    return _kernel().paths.missions_db


def _maybe_import_legacy_json(kernel: MissionKernel) -> None:
    """One-time safe import of valid legacy missions.json rows when canonical DB has none."""
    if not os.path.isfile(QUEUE):
        return
    if kernel.list_queue_items():
        return
    data = _io_safety.safe_json_load(QUEUE, [], list)
    if not isinstance(data, list) or not data:
        return
    for item in data:
        if isinstance(item, dict) and item.get("id"):
            kernel.upsert_queue_item(item)


def sync_projection() -> list[dict[str, Any]]:
    """Project canonical missions.db queue items atomically into QUEUE (missions.json)."""
    kernel = _kernel()
    items = kernel.list_queue_items()
    _io_safety.atomic_json_save(QUEUE, items)
    return items


def _load() -> list[dict[str, Any]]:
    kernel = _kernel()
    _maybe_import_legacy_json(kernel)
    return kernel.list_queue_items()


def _save(missions: list[dict[str, Any]]) -> None:
    """Write missions canonically into missions.db, then refresh the JSON projection."""
    kernel = _kernel()
    for m in missions:
        if isinstance(m, dict) and m.get("id"):
            kernel.upsert_queue_item(m)
    sync_projection()


def add(goal: str, tier: int = 0, domain: str = "general",
        budget_minutes: int = 60, deadline: str | None = None,
        source: str = "chat", engine: str | None = None) -> dict[str, Any]:
    mission: dict[str, Any] = {
        "id": uuid.uuid4().hex[:12],
        "goal": goal,
        "tier": int(tier),
        "domain": domain,
        "budget_minutes": int(budget_minutes),
        "deadline": deadline,
        "source": source,
        "status": "queued",
        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "attempts": 0,
        "evidence": [],
    }
    if engine:
        mission["engine"] = str(engine)
    kernel = _kernel()
    _maybe_import_legacy_json(kernel)
    kernel.upsert_queue_item(mission)
    sync_projection()
    if mission["tier"] >= 1:
        render_action_queue()
    return mission


def set_status(mission_id: str, status: str, note: str | None = None) -> dict[str, Any]:
    assert status in VALID_STATUS, f"status must be one of {VALID_STATUS}"
    kernel = _kernel()
    _maybe_import_legacy_json(kernel)
    for m in kernel.list_queue_items():
        if m["id"] == mission_id:
            m["status"] = status
            m["status_ts"] = time.time()
            if note:
                m.setdefault("notes", []).append(
                    {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "note": note})
            kernel.upsert_queue_item(m)
            sync_projection()
            if status in ("escalated", "rejected"):
                render_action_queue()
            return m
    raise KeyError(f"no mission {mission_id}")


def approve(mission_id: str, note: str | None = None) -> dict[str, Any]:
    """Approve a Tier-1 mission for autonomous execution. Refuses Tier-2."""
    kernel = _kernel()
    _maybe_import_legacy_json(kernel)
    for m in kernel.list_queue_items():
        if m["id"] == mission_id:
            if m.get("tier", 0) >= 2:
                raise PermissionError(
                    f"refused: mission {mission_id} is Tier-2 (always-ask) and cannot be one-tap approved"
                )
            if m.get("status") not in ("queued", "escalated"):
                raise ValueError(
                    f"mission {mission_id} status is {m.get('status')}, not queued/escalated"
                )
            m["approved_from_tier"] = m.get("tier", 1)
            m["approved_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            m["tier"] = 0
            m["status"] = "queued"
            m["status_ts"] = time.time()
            m.setdefault("notes", []).append({
                "ts": m["approved_at"],
                "note": note or "Approved via Tier-1 one-tap",
            })
            kernel.upsert_queue_item(m)
            sync_projection()
            render_action_queue()
            return m
    raise KeyError(f"no mission {mission_id}")


def attach_evidence(mission_id: str, claim_ids: list) -> dict[str, Any]:
    kernel = _kernel()
    _maybe_import_legacy_json(kernel)
    for m in kernel.list_queue_items():
        if m["id"] == mission_id:
            m.setdefault("evidence", []).extend(claim_ids)
            kernel.upsert_queue_item(m)
            sync_projection()
            return m
    raise KeyError(f"no mission {mission_id}")


def update(mission_id: str, fields: dict) -> dict[str, Any]:
    kernel = _kernel()
    _maybe_import_legacy_json(kernel)
    for m in kernel.list_queue_items():
        if m["id"] == mission_id:
            m.update(fields)
            kernel.upsert_queue_item(m)
            sync_projection()
            return m
    raise KeyError(f"no mission {mission_id}")


def bump_attempt(mission_id: str) -> dict[str, Any]:
    kernel = _kernel()
    _maybe_import_legacy_json(kernel)
    for m in kernel.list_queue_items():
        if m["id"] == mission_id:
            m["attempts"] = m.get("attempts", 0) + 1
            kernel.upsert_queue_item(m)
            sync_projection()
            return m
    raise KeyError(f"no mission {mission_id}")


def claim_next(worker_id: str, *, tier_max: int = 0, lease_ttl_s: float = 30.0) -> dict[str, Any] | None:
    """Atomically claim the next queued mission from canonical missions.db with a fencing token."""
    kernel = _kernel()
    _maybe_import_legacy_json(kernel)
    for m in kernel.list_queue_items():
        if m.get("status") == "queued" and m.get("tier", 0) <= tier_max:
            claim = kernel.claim_mission(m["id"], worker_id, lease_ttl_s=lease_ttl_s)
            if claim.get("claimed"):
                m["status"] = "in_progress"
                m["status_ts"] = time.time()
                m["lease_owner"] = worker_id
                m["lease_expires_at"] = claim["lease_expires_at"]
                m["fencing_token"] = claim["fencing_token"]
                m["attempt_id"] = claim["attempt_id"]
                kernel.upsert_queue_item(m)
                sync_projection()
                return m
    return None


def next_queued(tier_max: int = 0) -> dict[str, Any] | None:
    for m in _load():
        if m.get("status") == "queued" and m.get("tier", 0) <= tier_max:
            return m
    return None


def _deadline_tag(deadline: str | None) -> str:
    if not deadline:
        return ""
    try:
        import datetime as _dt
        dl = _dt.date.fromisoformat(str(deadline)[:10])
        days = (dl - _dt.date.today()).days
        if days < 0:
            return f" · **OVERDUE {-days}d** ({deadline})"
        if days == 0:
            return f" · **DUE TODAY** ({deadline})"
        if days <= 3:
            return f" · **DUE IN {days}d** ({deadline})"
        return f" · deadline: {deadline}"
    except ValueError:
        return f" · deadline: {deadline}"


def render_action_queue() -> str:
    """One card per Tier-1/2 mission that needs a human. This is the ONLY ask surface."""
    cards = [m for m in _load() if m.get("tier", 0) >= 1 and m.get("status") in ("queued", "escalated")]
    lines = ["# ACTION QUEUE", "",
             "Hub: [[Today]] · [[OMEGA-APEX]]", "",
             f"_Auto-rendered {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())} — "
             f"{len(cards)} decision(s) waiting. Nothing here blocks Tier-0 work._", ""]
    for m in cards:
        lines += [
            f"## [{TIER_NAMES.get(m.get('tier', 0), 'TIER-1 one-tap')}] {str(m.get('goal') or '')[:110]}",
            f"- id: `{m.get('id')}` · domain: {m.get('domain')} · source: {m.get('source')}"
            + _deadline_tag(m.get("deadline")),
            f"- status: **{m.get('status')}**",
            "- [ ] Approve   - [ ] Reject   - [ ] Edit & approve",
            "",
        ]
    _io_safety.atomic_text_save(ACTION_MD, "\n".join(lines))
    return ACTION_MD


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_add = sub.add_parser("add")
    p_add.add_argument("goal")
    p_add.add_argument("--tier", type=int, default=0, choices=(0, 1, 2))
    p_add.add_argument("--domain", default="general")
    p_add.add_argument("--budget-minutes", type=int, default=60)
    p_add.add_argument("--deadline")
    p_add.add_argument("--source", default="chat")
    p_set = sub.add_parser("set")
    p_set.add_argument("id")
    p_set.add_argument("status", choices=VALID_STATUS)
    p_set.add_argument("--note")
    p_app = sub.add_parser("approve")
    p_app.add_argument("id")
    p_app.add_argument("--note")
    p_ev = sub.add_parser("evidence")
    p_ev.add_argument("id")
    p_ev.add_argument("claim_ids", nargs="+")
    p_next = sub.add_parser("next")
    p_next.add_argument("--tier-max", type=int, default=0)
    p_ls = sub.add_parser("list")
    p_ls.add_argument("--all", action="store_true")
    sub.add_parser("render")
    sub.add_parser("sync")
    args = ap.parse_args()

    if args.cmd == "add":
        print(json.dumps(add(args.goal, args.tier, args.domain,
                             args.budget_minutes, args.deadline, args.source)))
    elif args.cmd == "set":
        print(json.dumps(set_status(args.id, args.status, args.note)))
    elif args.cmd == "approve":
        print(json.dumps(approve(args.id, args.note)))
    elif args.cmd == "evidence":
        print(json.dumps(attach_evidence(args.id, args.claim_ids)))
    elif args.cmd == "next":
        m = next_queued(args.tier_max)
        print(json.dumps(m) if m else "{}")
    elif args.cmd == "list":
        for m in _load():
            if args.all or m["status"] in ("queued", "in_progress"):
                print(f"{m['id']}  T{m['tier']}  {m['status']:<11}  {m['goal'][:80]}")
    elif args.cmd == "render":
        print(render_action_queue())
    elif args.cmd == "sync":
        print(json.dumps({"db": queue_db_path(), "count": len(sync_projection())}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
