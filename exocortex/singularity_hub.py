#!/usr/bin/env python3
"""singularity_hub — unified status + morning brief across all layers (Wave 3).

Stdlib-only, read-only file scans (no network, no distill/scan side
effects) so status stays fast (<100ms target). Output schema is the one
consumed by the Android OmegaSingularityHub and the omega CLI:
mind / sniper / ripper / vscreen / evolution / ready_actions_count /
updated_ts.
"""
from __future__ import annotations

import logging
import argparse
import importlib
import importlib.util
import json
import os
import re
import sys
import time
from datetime import datetime, UTC

_OMEGA_LOG = logging.getLogger(__name__)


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


_SELLER_AD_PATTERNS = (
    re.compile(r"(?i)\[\s*(?:for\s*hire|offer|offering)\s*\]"),
    re.compile(r"(?i)^\s*(?:for\s*hire|offering)\s*[:\-]"),
    re.compile(r"(?i)\b(?:available\s+for\s+(?:hire|work)|offering\s+my\s+services|hire\s+me\b)"),
)


def _compounding_block(root: str, deals: list) -> dict:
    """Federation/compounding counters: stores, distilled rules, seller leaks."""
    stores_dbs: list = []
    stores_candidates = [
        os.path.join(root, "stores.json"),
    ]
    env_stores = os.environ.get("OMEGA_STORES")
    if env_stores:
        stores_candidates.append(os.path.expanduser(env_stores))
    stores_candidates.append(os.path.expanduser("~/.antigem/omega/stores.json"))
    stores_candidates.append("/sdcard/Documents/OmegaVault/omega_shared/stores.json")
    seen_stores_paths: set[str] = set()
    for cand in stores_candidates:
        if cand in seen_stores_paths:
            continue
        seen_stores_paths.add(cand)
        data = _read_json(cand, {})
        if isinstance(data, dict) and isinstance(data.get("dbs"), list):
            stores_dbs = data["dbs"]
            break
    distilled_path = os.path.join(root, "evolution", "distilled_rules.jsonl")
    if os.path.exists(distilled_path):
        distilled_count = _count_jsonl(distilled_path)
    else:
        distilled_count = _count_jsonl(os.path.expanduser("~/.antigem/state/self_evolve.jsonl"))
    seller_leak_count = 0
    for deal in deals or []:
        if not isinstance(deal, dict):
            continue
        title = str(deal.get("title") or "")
        body = str(deal.get("body") or "")
        if any(p.search(title) or p.search(body) for p in _SELLER_AD_PATTERNS):
            seller_leak_count += 1
    return {
        "ok": True,
        "federated_dbs": len(stores_dbs),
        "distilled_rules": int(distilled_count),
        "seller_ads_remaining": int(seller_leak_count),
    }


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


def _build123_blocks(root: str, *, sync_om: bool = True) -> dict:
    """OM / sandbox / vibe / quota blocks (guarded; status must never crash)."""
    blocks: dict[str, object] = {}
    try:
        om_mod = _load_sibling("observational_memory")
        if om_mod is not None:
            if sync_om:
                try:
                    om_mod.sync_sources(root=root)
                except Exception as exc:  # sync is best-effort inside status
                    blocks["om_sync_error"] = f"{type(exc).__name__}: {exc}"
            blocks["om"] = om_mod.status(root=root)
        else:
            blocks["om"] = {"ok": False, "error": "observational_memory unavailable"}
    except Exception as exc:
        blocks["om"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    try:
        sandbox_mod = _load_sibling("artifact_sandbox")
        blocks["sandbox"] = sandbox_mod.status(root=root) if sandbox_mod is not None else {
            "ok": False, "error": "artifact_sandbox unavailable", "sandbox_trajectories": 0}
    except Exception as exc:
        blocks["sandbox"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "sandbox_trajectories": 0}
    try:
        vibe_mod = _load_sibling("vibe_shield")
        if vibe_mod is not None:
            blocks["vibe"] = vibe_mod.status(root=root)
            blocks["quota"] = blocks["vibe"].get("quota") if isinstance(blocks["vibe"], dict) else {}
        else:
            blocks["vibe"] = {"ok": False, "error": "vibe_shield unavailable"}
            blocks["quota"] = {"ok": False, "error": "vibe_shield unavailable"}
    except Exception as exc:
        blocks["vibe"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        blocks["quota"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return blocks


_EXOCORTEX_MODULES = (
    "mind_mirror",
    "deal_sniper",
    "netcap_ripper",
    "vscreen_missions",
    "self_evolve",
    "omega_arsenal",
    "observational_memory",
    "artifact_sandbox",
    "vibe_shield",
    "persistent_runner",
    "oc_persist",
    "mission_queue",
    "claim_ledger",
    "routing",
    "memory_door",
    "mutation_runner",
    "orchestrator",
    "deadline_sync",
)


def _probe_json(path: str) -> tuple[bool, bool, object]:
    """Return (exists, valid_json, data)."""
    if not path or not os.path.exists(path):
        return False, True, None
    try:
        with open(path, encoding="utf-8") as f:
            return True, True, json.load(f)
    except (OSError, ValueError, json.JSONDecodeError):
        return True, False, None


def _exocortex_module_health(root: str, core_blocks: dict, *, arsenal_ok: bool) -> dict:
    """Fast read-only health registry across all 18 operational Exocortex modules."""
    here = os.path.dirname(os.path.abspath(__file__))
    modules: dict[str, dict] = {}
    degraded: list[str] = []

    def _record(name: str, ok: bool, state_exists: bool, **extra) -> None:
        entry = {"ok": bool(ok), "wired": True, "state_exists": bool(state_exists), **extra}
        modules[name] = entry
        if not ok and name not in degraded:
            degraded.append(name)

    def _src_ok(name: str) -> bool:
        return os.path.isfile(os.path.join(here, f"{name}.py"))

    om_blk = core_blocks.get("om") if isinstance(core_blocks.get("om"), dict) else {}
    om_ok = _src_ok("observational_memory") and bool(om_blk.get("ok", True)) and not core_blocks.get("om_sync_error")
    _record("observational_memory", om_ok, os.path.exists(os.path.join(root, "om", "OBSERVATIONS.md")),
            observations=int(om_blk.get("observations") or 0),
            error=core_blocks.get("om_sync_error") or om_blk.get("error") or "")

    sb_blk = core_blocks.get("sandbox") if isinstance(core_blocks.get("sandbox"), dict) else {}
    _record("artifact_sandbox", _src_ok("artifact_sandbox") and bool(sb_blk.get("ok", True)),
            os.path.isdir(os.path.join(root, "sandboxes", "trajectories")),
            trajectories=int(sb_blk.get("sandbox_trajectories") or 0))

    vb_blk = core_blocks.get("vibe") if isinstance(core_blocks.get("vibe"), dict) else {}
    _record("vibe_shield", _src_ok("vibe_shield") and bool(vb_blk.get("ok", True)),
            bool(isinstance(vb_blk.get("quota"), dict) and vb_blk["quota"]))

    _record("mind_mirror", _src_ok("mind_mirror"), os.path.exists(os.path.join(root, "mind", "events.jsonl")))
    _record("deal_sniper", _src_ok("deal_sniper"), os.path.exists(os.path.join(root, "sniper", "deals.json")))
    _record("netcap_ripper", _src_ok("netcap_ripper"), os.path.exists(os.path.join(root, "ripper", "blueprints.json")))
    _record("vscreen_missions", _src_ok("vscreen_missions"), os.path.exists(os.path.join(root, "vscreen", "jobs.json")))
    _record("self_evolve", _src_ok("self_evolve"), os.path.exists(os.path.join(root, "evolution", "candidates.json")))
    _record("omega_arsenal", _src_ok("omega_arsenal"),
            os.path.exists(os.path.join(root, "arsenal", "health.json")), healthy_flag=arsenal_ok)

    q_path = os.environ.get("OMEGA_QUEUE") or os.path.join(root, "queue", "missions.json")
    q_ex, q_valid, q_data = _probe_json(q_path)
    q_rows = q_data if isinstance(q_data, list) else []
    q_queued = [m for m in q_rows if isinstance(m, dict) and m.get("status") == "queued"]
    q_tier1 = [m for m in q_queued if int(m.get("tier") or 0) == 1]
    queue_summary = {
        "ok": _src_ok("mission_queue") and q_valid,
        "total": len(q_rows),
        "queued": len(q_queued),
        "tier1_queued": len(q_tier1),
        "path": q_path,
    }
    _record("mission_queue", queue_summary["ok"], q_ex, queued=len(q_queued), tier1_queued=len(q_tier1))

    l_path = os.environ.get("OMEGA_LEDGER") or os.path.join(root, "ledger", "claims.jsonl")
    l_ex = os.path.exists(l_path)
    l_count = _count_jsonl(l_path)
    ledger_summary = {"ok": _src_ok("claim_ledger"), "claims": l_count, "path": l_path}
    _record("claim_ledger", ledger_summary["ok"], l_ex, claims=l_count)

    oc_path = os.environ.get("OMEGA_OC_PERSIST_STATE") or os.path.join(
        os.path.expanduser("~"), ".antigem", "state", "opencode_persist.json"
    )
    oc_ex, oc_valid, oc_data = _probe_json(oc_path)
    oc_active = bool(oc_data.get("active")) if isinstance(oc_data, dict) else False
    _record("oc_persist", _src_ok("oc_persist") and oc_valid, oc_ex, active=oc_active)

    pr_path = os.environ.get("OMEGA_PERSIST_STATE") or os.path.join(root, "persist", "state.json")
    pr_ex, pr_valid, pr_data = _probe_json(pr_path)
    pr_status = str(pr_data.get("status") or "idle") if isinstance(pr_data, dict) else "idle"
    persistent_summary = {
        "ok": _src_ok("persistent_runner") and pr_valid,
        "runner_status": pr_status,
        "oc_persist_active": oc_active,
        "state_exists": pr_ex or oc_ex,
    }
    _record("persistent_runner", persistent_summary["ok"], pr_ex, status=pr_status)

    sp_path = os.environ.get("OMEGA_ROUTING_SPEND") or os.path.join(root, "ledger", "routing_spend.json")
    sp_ex, sp_valid, _ = _probe_json(sp_path)
    _record("routing", _src_ok("routing") and sp_valid, sp_ex)

    notes_path = os.environ.get("OMEGA_NOTES_DB") or os.path.join(root, "notes_fts5.db")
    _record("memory_door", _src_ok("memory_door"), os.path.exists(notes_path))

    mut_path = os.environ.get("OMEGA_MUTATION_STATE") or os.path.join(root, "ledger", "mutation_status.json")
    mut_ex, mut_valid, _ = _probe_json(mut_path)
    _record("mutation_runner", _src_ok("mutation_runner") and mut_valid, mut_ex)

    cp_path = os.environ.get("OMEGA_CHECKPOINT") or os.path.join(root, "queue", "checkpoints.json")
    cp_ex, cp_valid, _ = _probe_json(cp_path)
    _record("orchestrator", _src_ok("orchestrator") and cp_valid, cp_ex)

    _record("deadline_sync", _src_ok("deadline_sync"),
            os.path.exists("/sdcard/Documents/OmegaVault/Today.md")
            or os.path.exists(os.path.expanduser("~/projects/GOALS.md")))

    total = len(_EXOCORTEX_MODULES)
    healthy = sum(1 for name in _EXOCORTEX_MODULES if modules.get(name, {}).get("ok"))
    silent = [name for name in _EXOCORTEX_MODULES if name not in modules]
    unwired = [name for name in _EXOCORTEX_MODULES if not modules.get(name, {}).get("wired")]
    return {
        "modules": modules,
        "module_health": {
            "ok": len(degraded) == 0 and not silent and not unwired,
            "healthy": healthy,
            "total": total,
            "degraded": degraded,
            "silent": silent,
            "unwired": unwired,
        },
        "persistent": persistent_summary,
        "queue": queue_summary,
        "ledger": ledger_summary,
    }


def get_status(*, sync_om: bool = True) -> dict:
    """Single clean JSON snapshot across all Exocortex layers."""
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

    now = time.time()
    _b123 = _build123_blocks(root, sync_om=sync_om)
    reg = _exocortex_module_health(root, _b123, arsenal_ok=bool(arsenal_health.get("ok")))
    ready = (
        cand_statuses.get("STAGED_FOR_APPROVAL", 0)
        + deal_statuses.get("proof_ready", 0)
        + job_statuses.get("queued", 0)
        + job_statuses.get("running", 0)
        + int(reg["queue"].get("tier1_queued") or 0)
    )
    out = {
        "ok": bool(reg["module_health"]["ok"]),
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
            "sandbox_trajectories": int((_b123.get("sandbox") or {}).get("sandbox_trajectories") or 0)
            if isinstance(_b123.get("sandbox"), dict) else 0,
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
        "om": _b123.get("om", {}),
        "sandbox": _b123.get("sandbox", {}),
        "vibe": _b123.get("vibe", {}),
        "quota": _b123.get("quota", {}),
        "persistent": reg["persistent"],
        "queue": reg["queue"],
        "ledger": reg["ledger"],
        "modules": reg["modules"],
        "module_health": reg["module_health"],
        "compounding": _compounding_block(root, deals),
    }
    if _b123.get("om_sync_error"):
        out["om_sync_error"] = _b123["om_sync_error"]
    return out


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
        f"- Observational Memory: {snap['om'].get('observations', 0)} observation(s), {snap['om'].get('chars', 0)} chars, {snap['om'].get('superseded', 0)} superseded",
        f"- Sandbox: {snap['sandbox'].get('sandbox_trajectories', 0)} trajectory receipt(s)",
        f"- Vibe / Quota: {snap['quota'].get('action', 'UNKNOWN')} (min={snap['quota'].get('min_remaining_pct', '?')}%)",
        f"- Persistent: runner={snap['persistent'].get('runner_status', 'idle')}, oc_persist_active={snap['persistent'].get('oc_persist_active', False)}",
        f"- Queue: {snap['queue'].get('queued', 0)} queued ({snap['queue'].get('tier1_queued', 0)} Tier-1 one-tap), {snap['queue'].get('total', 0)} total",
        f"- Ledger: {snap['ledger'].get('claims', 0)} verified claim record(s)",
        f"- Module Health: {snap['module_health']['healthy']}/{snap['module_health']['total']} healthy (silent={len(snap['module_health']['silent'])}, unwired={len(snap['module_health']['unwired'])})",
    ]
    if snap["module_health"]["degraded"]:
        lines.append("- Degraded modules: " + ", ".join(snap["module_health"]["degraded"]))
    if snap.get("om_sync_error"):
        lines.append(f"- OM Sync Warning: {snap['om_sync_error']}")
    if isinstance(last_run, dict) and last_run.get("morning_summary"):
        lines.append(f"- Last sleep run: {last_run['morning_summary']}")
    markdown = "\n".join(lines) + "\n"
    return {
        "ok": bool(snap.get("ok", True)),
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
            "om_observations": snap["om"].get("observations", 0),
            "sandbox_trajectories": snap["sandbox"].get("sandbox_trajectories", 0),
            "queue_queued": snap["queue"].get("queued", 0),
            "queue_tier1": snap["queue"].get("tier1_queued", 0),
            "ledger_claims": snap["ledger"].get("claims", 0),
            "modules_healthy": snap["module_health"]["healthy"],
            "modules_total": snap["module_health"]["total"],
        },
        "status": snap,
        "generated_ts": time.time(),
    }


def _load_sibling(name: str):
    """Load a sibling exocortex module, preferring exocortex/<name>.py over shadowed globals."""
    here = os.path.dirname(os.path.abspath(__file__))
    sibling = os.path.join(here, f"{name}.py")
    pkg_name = f"exocortex.{name}"
    if pkg_name in sys.modules and sys.modules[pkg_name] is not None:
        return sys.modules[pkg_name]
    existing = sys.modules.get(name)
    if existing is not None:
        mod_file = getattr(existing, "__file__", "") or ""
        if mod_file and os.path.dirname(os.path.abspath(mod_file)) == here:
            return existing
    if os.path.exists(sibling):
        try:
            return importlib.import_module(pkg_name)
        except Exception as _exc:
            _OMEGA_LOG.debug("suppressed %s at singularity_hub.py:543: %s", type(_exc).__name__, _exc)
        spec = importlib.util.spec_from_file_location(name, sibling)
        if spec is not None and spec.loader is not None:
            module = importlib.util.module_from_spec(spec)
            sys.modules.setdefault(name, module)
            spec.loader.exec_module(module)
            return module
    try:
        return importlib.import_module(name)
    except Exception:
        return None


def _om_reflect_triggers(om_mod, root: str, threshold_chars: int) -> tuple[bool, str, int]:
    """Detect whether OBSERVATIONS.md needs reflection (size, conflicts, or noise)."""
    st = om_mod.status(root=root)
    chars = int(st.get("chars") or 0)
    if chars >= int(threshold_chars):
        return True, "above_threshold", chars
    p = om_mod._paths(root)
    rows = om_mod._all_observation_rows(p)
    seen_assigns: dict[str, set[str]] = {}
    day_texts: dict[str, list[str]] = {}
    for row in rows:
        txt = str(row.get("text") or "")
        cleaned = om_mod._sanitize_and_gate(txt)
        if not cleaned or cleaned != txt:
            return True, "unreflected_noise", chars
        day = str(row.get("observed_date") or "")
        prior_same_day = day_texts.get(day, [])
        if om_mod._is_near_dup_text(txt, prior_same_day):
            return True, "unreflected_noise", chars
        day_texts.setdefault(day, []).append(txt)
        assign = om_mod._assigned_value(txt)
        if assign:
            _, _, subj = om_mod.classify_observation(txt)
            vals = seen_assigns.setdefault(subj, set())
            vals.add(assign[1])
            if len(vals) > 1:
                return True, "contradicted_assignments", chars
    return False, "clean_below_threshold", chars


def connect(offline: bool = False, *, reflect_threshold_chars: int = 40000) -> dict:
    """End-to-end connectivity pipeline (`connect` / `sync-all`).

    1. mind_mirror.distill() — clean UI chrome, merge near-duplicate
       scroll frames, recompute Bayesian posteriors + spotted entities.
    2. mind_mirror.scout_pending(limit=10, offline=offline) — scout cards.
    3. deal_sniper.scan_sources(offline=offline, include_mind=True) —
       reclassifies mind signals, cleaning stale false-positive deals.
    4. observational_memory.sync_sources() — sync new events into OM.
    5. observational_memory.reflect() — auto-trigger when over threshold,
       contradicted assignments exist, or unreflected noise is present.
    6. omega_arsenal.health() — 4/4 fused-engine live check.
    7. get_status(sync_om=False) — unified snapshot without double OM sync.
    """
    root = singularity_root()
    steps: dict[str, dict] = {}
    raw: dict[str, object] = {}

    def _run(name: str, fn, summarize) -> None:
        started = time.perf_counter()
        try:
            result = fn()
            ms = round((time.perf_counter() - started) * 1000, 3)
            steps[name] = {"ok": True, "ms": ms, **summarize(result)}
            raw[name] = result
        except Exception as exc:  # per-step isolation: later steps still run
            ms = round((time.perf_counter() - started) * 1000, 3)
            steps[name] = {"ok": False, "ms": ms, "error": f"{type(exc).__name__}: {exc}"[:300]}
            raw[name] = None

    def _distill():
        module = _load_sibling("mind_mirror")
        if module is None:
            raise RuntimeError("mind_mirror module unavailable")
        return module.distill()

    def _scout():
        module = _load_sibling("mind_mirror")
        if module is None:
            raise RuntimeError("mind_mirror module unavailable")
        return module.scout_pending(limit=10, offline=bool(offline))

    def _scan():
        module = _load_sibling("deal_sniper")
        if module is None:
            raise RuntimeError("deal_sniper module unavailable")
        return module.scan_sources(offline=bool(offline), include_mind=True)

    def _om_sync():
        module = _load_sibling("observational_memory")
        if module is None:
            raise RuntimeError("observational_memory module unavailable")
        return module.sync_sources(root=root)

    def _om_reflect():
        module = _load_sibling("observational_memory")
        if module is None:
            raise RuntimeError("observational_memory module unavailable")
        triggered, reason, chars_before = _om_reflect_triggers(module, root, reflect_threshold_chars)
        if not triggered:
            return {
                "ok": True,
                "triggered": False,
                "trigger_reason": reason,
                "reflected": False,
                "superseded_count": 0,
                "dropped_green": 0,
                "chars_before": chars_before,
                "chars_after": chars_before,
                "chars_saved": 0,
            }
        res = module.reflect(root=root, threshold_chars=reflect_threshold_chars, force=True)
        c_before = int(res.get("chars_before") or chars_before)
        c_after = int(res.get("chars_after") or c_before)
        return {
            "ok": bool(res.get("ok")),
            "triggered": True,
            "trigger_reason": reason,
            "reflected": bool(res.get("reflected")),
            "superseded_count": int(res.get("superseded_count") or 0),
            "dropped_green": int(res.get("dropped_green") or 0),
            "chars_before": c_before,
            "chars_after": c_after,
            "chars_saved": max(0, c_before - c_after),
        }

    def _health():
        module = _load_sibling("omega_arsenal")
        if module is None:
            raise RuntimeError("omega_arsenal module unavailable")
        return module.health()

    def _snap_status():
        return get_status(sync_om=False)

    _run("distill", _distill, lambda r: {
        "ok": bool(r.get("ok")) if isinstance(r, dict) else False,
        "event_count": r.get("event_count") if isinstance(r, dict) else None,
        "raw_event_count": r.get("raw_event_count") if isinstance(r, dict) else None,
        "merged_duplicates": r.get("merged_duplicates") if isinstance(r, dict) else None,
        "mind_model_chars": r.get("mind_model_chars") if isinstance(r, dict) else None,
        "repos": (r.get("repos") or [])[:10] if isinstance(r, dict) else [],
        "entities_spotted": (r.get("entities_spotted") or [])[:15] if isinstance(r, dict) else [],
        "top_focus": (r.get("top_focus") or [])[:8] if isinstance(r, dict) else [],
    })
    _run("scout_pending", _scout, lambda r: {
        "ok": bool(r.get("ok")) if isinstance(r, dict) else False,
        "cards_created": r.get("cards_created") if isinstance(r, dict) else None,
        "repos": (r.get("repos") or [])[:10] if isinstance(r, dict) else [],
        "entities_resolved": (r.get("entities_resolved") or [])[:10] if isinstance(r, dict) else [],
    })
    _run("scan_sources", _scan, lambda r: {
        "ok": bool(r.get("ok")) if isinstance(r, dict) else False,
        "count": r.get("count") if isinstance(r, dict) else None,
        "added": r.get("added") if isinstance(r, dict) else None,
        "excluded_count": r.get("excluded_count") if isinstance(r, dict) else None,
        "stale_mind_removed": r.get("stale_mind_removed") if isinstance(r, dict) else None,
        "source_errors": (r.get("source_errors") or {}) if isinstance(r, dict) else {},
    })
    _run("om_sync", _om_sync, lambda r: {
        "ok": bool(r.get("ok")) if isinstance(r, dict) else False,
        "ingested": r.get("ingested") if isinstance(r, dict) else None,
        "added": r.get("added") if isinstance(r, dict) else None,
        "cursor": r.get("cursor") if isinstance(r, dict) else None,
    })
    _run("om_reflect", _om_reflect, lambda r: {
        "ok": bool(r.get("ok")) if isinstance(r, dict) else False,
        "triggered": bool(r.get("triggered")) if isinstance(r, dict) else False,
        "trigger_reason": r.get("trigger_reason") if isinstance(r, dict) else "",
        "reflected": bool(r.get("reflected")) if isinstance(r, dict) else False,
        "superseded_count": r.get("superseded_count") if isinstance(r, dict) else 0,
        "dropped_green": r.get("dropped_green") if isinstance(r, dict) else 0,
        "chars_before": r.get("chars_before") if isinstance(r, dict) else 0,
        "chars_after": r.get("chars_after") if isinstance(r, dict) else 0,
        "chars_saved": r.get("chars_saved") if isinstance(r, dict) else 0,
    })
    _run("health", _health, lambda r: {
        "ok": bool(r.get("ok")) if isinstance(r, dict) else False,
        "healthy": r.get("healthy") if isinstance(r, dict) else None,
        "total": r.get("total") if isinstance(r, dict) else None,
        "engines": [
            {"name": e.get("name"), "ok": e.get("ok")}
            for e in (r.get("engines") or []) if isinstance(e, dict)
        ] if isinstance(r, dict) else [],
    })
    # Alias key so consumers looking for the arsenal step name also find it.
    if "health" in steps:
        steps["arsenal_health"] = dict(steps["health"])
    _run("status", _snap_status, lambda r: {
        "ok": bool(r.get("ok")) if isinstance(r, dict) else False,
        "ready_actions_count": r.get("ready_actions_count") if isinstance(r, dict) else None,
    })

    snap = raw.get("status") if isinstance(raw.get("status"), dict) else get_status(sync_om=False)
    connected = all(
        isinstance(step, dict) and step.get("ok")
        for step in (
            steps.get("distill"),
            steps.get("scout_pending"),
            steps.get("scan_sources"),
            steps.get("om_sync"),
            steps.get("om_reflect"),
            steps.get("health"),
        )
    )
    steps_list = [
        {"name": name, **steps[name]}
        for name in ("distill", "scout_pending", "scan_sources", "om_sync", "om_reflect", "health", "status")
        if name in steps
    ]
    return {
        **snap,
        "ok": bool(connected),
        "connected": bool(connected),
        "offline": bool(offline),
        "steps": steps,
        "step_timings": steps,
        "steps_list": steps_list,
        "distill": steps.get("distill", {}),
        "scout_pending": steps.get("scout_pending", {}),
        "scan_sources": steps.get("scan_sources", {}),
        "deal_scan": steps.get("scan_sources", {}),
        "health": steps.get("health", {}),
        "arsenal_health": steps.get("arsenal_health", {}),
        "om_sync": steps.get("om_sync", {}),
        "om_reflect": steps.get("om_reflect", {}),
        "generated_ts": time.time(),
    }


def sync_all(offline: bool = False) -> dict:
    """Alias for connect() (CLI alias: sync-all)."""
    return connect(offline=offline)


def main() -> int:
    ap = argparse.ArgumentParser(description="singularity_hub — unified Singularity status/brief")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("morning-brief", aliases=["brief"])
    p_connect = sub.add_parser("connect", aliases=["sync-all"])
    p_connect.add_argument("--offline", action="store_true")
    args = ap.parse_args()
    if args.cmd in ("morning-brief", "brief"):
        result = morning_brief()
    elif args.cmd in ("connect", "sync-all"):
        result = connect(offline=bool(getattr(args, "offline", False)))
    else:
        result = get_status()
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
