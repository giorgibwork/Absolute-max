#!/usr/bin/env python3
"""singularity_hub — unified status + morning brief across all layers (Wave 3).

Stdlib-only, read-only file scans (no network, no distill/scan side
effects) so status stays fast (<100ms target). Output schema is the one
consumed by the Android OmegaSingularityHub and the omega CLI:
mind / sniper / ripper / vscreen / evolution / ready_actions_count /
updated_ts.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime, UTC


def singularity_root() -> str:
    shared = os.environ.get("OMEGA_SHARED_ROOT")
    if shared:
        return shared
    queue = os.environ.get("OMEGA_QUEUE")
    if queue:
        return os.path.dirname(os.path.dirname(os.path.abspath(queue)))
    sdcard = "/sdcard/Documents/OmegaVault/omega_shared"
    if os.path.exists(sdcard):
        return sdcard
    return os.path.expanduser("~/.antigem/omega")


def _read_json(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, ValueError, OSError):
        return default


def _count_jsonl(path: str) -> int:
    if not os.path.exists(path):
        return 0
    try:
        with open(path, encoding="utf-8") as f:
            return sum(1 for line in f if line.strip())
    except OSError:
        return 0


def _read_jsonl(path: str) -> list:
    if not os.path.exists(path):
        return []
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except (json.JSONDecodeError, ValueError):
                        continue
    except OSError:
        return []
    return rows


def _as_list(data) -> list:
    if isinstance(data, dict):
        for key in ("deals", "blueprints", "jobs", "candidates", "items"):
            if isinstance(data.get(key), list):
                return data[key]
        return []
    return data if isinstance(data, list) else []


def _count_by(rows: list, field: str) -> dict:
    counts: dict[str, int] = {}
    for row in rows:
        if isinstance(row, dict):
            value = str(row.get(field) or "new")
            counts[value] = counts.get(value, 0) + 1
    return counts


def get_status() -> dict:
    """Single clean JSON snapshot across mind/sniper/ripper/vscreen/evolution."""
    root = singularity_root()
    mind_dir = os.path.join(root, "mind")
    events = _count_jsonl(os.path.join(mind_dir, "events.jsonl"))
    scout_cards = _count_jsonl(os.path.join(mind_dir, "scout_cards.jsonl"))
    model_path = os.path.join(mind_dir, "MIND_MODEL.md")
    model_chars = 0
    if os.path.exists(model_path):
        try:
            with open(model_path, encoding="utf-8") as f:
                model_chars = len(f.read())
        except OSError:
            model_chars = 0
    taste = _read_json(os.path.join(mind_dir, "taste_graph.json"), {})
    top_focus = taste.get("top_focus") if isinstance(taste, dict) else []

    deals = _as_list(_read_json(os.path.join(root, "sniper", "deals.json"), []))
    deal_statuses = _count_by(deals, "status")
    blueprints = _as_list(_read_json(os.path.join(root, "ripper", "blueprints.json"), []))
    jobs = _as_list(_read_json(os.path.join(root, "vscreen", "jobs.json"), []))
    job_statuses = _count_by(jobs, "status")
    candidates = _as_list(_read_json(os.path.join(root, "evolution", "candidates.json"), []))
    cand_statuses = _count_by(candidates, "status")
    runs = _count_jsonl(os.path.join(root, "evolution", "runs.jsonl"))

    arsenal_dir = os.path.join(root, "arsenal")
    arsenal_history = _count_jsonl(os.path.join(arsenal_dir, "history.jsonl"))
    arsenal_health = _read_json(os.path.join(arsenal_dir, "health.json"), {})
    if not isinstance(arsenal_health, dict):
        arsenal_health = {}
    arsenal_last_runs = _read_json(os.path.join(arsenal_dir, "last_runs.json"), {})
    arsenal_runs = arsenal_last_runs.get("runs") if isinstance(arsenal_last_runs, dict) else {}
    arsenal_runs_count = len(arsenal_runs) if isinstance(arsenal_runs, dict) else 0

    ready = (
        cand_statuses.get("STAGED_FOR_APPROVAL", 0)
        + deal_statuses.get("proof_ready", 0)
        + job_statuses.get("queued", 0)
        + job_statuses.get("running", 0)
    )
    now = time.time()
    return {
        "ok": True,
        "root": root,
        "updated_ts": now,
        "updated_at": datetime.fromtimestamp(now, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ready_actions_count": ready,
        "mind": {
            "events": events,
            "event_count": events,
            "scout_cards": scout_cards,
            "mind_model_chars": model_chars,
            "top_focus": top_focus or [],
        },
        "sniper": {
            "deals": len(deals),
            "count": len(deals),
            "by_status": deal_statuses,
            "new": deal_statuses.get("new", 0),
            "proof_ready": deal_statuses.get("proof_ready", 0),
            "dismissed": deal_statuses.get("dismissed", 0),
            "sent": deal_statuses.get("sent", 0),
            "top_deals": [
                {"id": d.get("id"), "title": d.get("title"), "score": d.get("score"), "lane": d.get("lane"), "status": d.get("status")}
                for d in deals[:3] if isinstance(d, dict)
            ],
        },
        "ripper": {
            "blueprints": len(blueprints),
            "count": len(blueprints),
            "slugs": [b.get("slug") for b in blueprints if isinstance(b, dict)],
        },
        "vscreen": {
            "jobs": len(jobs),
            "count": len(jobs),
            "by_status": job_statuses,
            "queued": job_statuses.get("queued", 0),
            "running": job_statuses.get("running", 0),
            "completed": job_statuses.get("completed", 0),
            "cancelled": job_statuses.get("cancelled", 0),
        },
        "evolution": {
            "candidates": len(candidates),
            "count": len(candidates),
            "by_status": cand_statuses,
            "staged": cand_statuses.get("STAGED_FOR_APPROVAL", 0),
            "staged_for_approval": cand_statuses.get("STAGED_FOR_APPROVAL", 0),
            "passed": sum(1 for c in candidates if isinstance(c, dict) and c.get("verdict") == "PASS"),
            "killed": sum(1 for c in candidates if isinstance(c, dict) and c.get("verdict") == "KILL"),
            "approved": cand_statuses.get("APPROVED_READY_TO_INSTALL", 0),
            "rejected": cand_statuses.get("REJECTED", 0),
            "runs": runs,
            "runs_count": runs,
        },
        "arsenal": {
            "history": arsenal_history,
            "history_count": arsenal_history,
            "count": arsenal_history,
            "runs": arsenal_history,
            "last_runs_count": arsenal_runs_count,
            "healthy": int(arsenal_health.get("healthy") or 0),
            "total": int(arsenal_health.get("total") or 4),
            "ok": bool(arsenal_health.get("ok")),
        },
    }


def status() -> dict:
    return get_status()


def morning_brief() -> dict:
    """Concise markdown morning brief + JSON summary of overnight discovery/build/verify."""
    snap = get_status()
    root = snap["root"]
    taste = _read_json(os.path.join(root, "mind", "taste_graph.json"), {})
    repos = (taste.get("repos") if isinstance(taste, dict) else []) or []
    runs = _read_jsonl(os.path.join(root, "evolution", "runs.jsonl"))
    last_run = runs[-1] if runs else {}

    lines = [
        "# Morning Brief — Singularity OS",
        "",
        f"- Ready actions waiting for you: **{snap['ready_actions_count']}**",
        f"- Mind signals captured: {snap['mind']['events']} event(s), {snap['mind']['scout_cards']} scout card(s)",
    ]
    if snap["mind"]["top_focus"]:
        lines.append("- Top focus: " + ", ".join(str(x) for x in snap["mind"]["top_focus"][:6]))
    if repos:
        lines.append("- Repos/tools spotted: " + ", ".join(str(r) for r in repos[:5]))
    lines += [
        f"- Sniper: {snap['sniper']['deals']} deal(s), {snap['sniper']['proof_ready']} proof(s) ready to send (human-gated)",
    ]
    for deal in snap["sniper"]["top_deals"]:
        lines.append(f"  - [{deal.get('score')}] {deal.get('title')} ({deal.get('lane')}, {deal.get('status')})")
    lines += [
        f"- Ripper: {snap['ripper']['blueprints']} blueprint(s) built" + (": " + ", ".join(str(s) for s in snap["ripper"]["slugs"][:5]) if snap["ripper"]["slugs"] else ""),
        f"- VScreen: {snap['vscreen']['jobs']} job(s), {snap['vscreen']['queued']} queued, {snap['vscreen']['completed']} completed",
        f"- Evolution: {snap['evolution']['staged']} candidate(s) staged for approval, {snap['evolution']['killed']} killed by the prosecutor, {snap['evolution']['runs']} sleep run(s)",
        f"- Arsenal: {snap['arsenal']['history_count']} run(s), {snap['arsenal']['healthy']}/{snap['arsenal']['total']} engines healthy",
    ]
    if isinstance(last_run, dict) and last_run.get("morning_summary"):
        lines.append(f"- Last sleep run: {last_run['morning_summary']}")
    markdown = "\n".join(lines) + "\n"
    return {
        "ok": True,
        "markdown": markdown,
        "brief": markdown,
        "summary": {
            "ready_actions_count": snap["ready_actions_count"],
            "mind_events": snap["mind"]["events"],
            "deals": snap["sniper"]["deals"],
            "proof_ready": snap["sniper"]["proof_ready"],
            "blueprints": snap["ripper"]["blueprints"],
            "vscreen_queued": snap["vscreen"]["queued"],
            "evolution_staged": snap["evolution"]["staged"],
            "evolution_killed": snap["evolution"]["killed"],
            "sleep_runs": snap["evolution"]["runs"],
            "arsenal_history": snap["arsenal"]["history_count"],
            "arsenal_healthy": snap["arsenal"]["healthy"],
            "arsenal_total": snap["arsenal"]["total"],
        },
        "status": snap,
        "generated_ts": time.time(),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="singularity_hub — unified Singularity status/brief")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("morning-brief", aliases=["brief"])
    args = ap.parse_args()
    result = morning_brief() if args.cmd in ("morning-brief", "brief") else get_status()
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
