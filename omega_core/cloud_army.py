"""OMEGA APEX v12.0 — $0 Cloud Compute Army Remote Control (`omega cloud`).

Controls free-tier GitHub Actions compute matrices straight from your phone (`gh` CLI, $0.00):
- `cloud_status()`: live status of recent cloud runs across Absolute-max, omega-cloud-bots,
  and polymarket-scout.
- `cloud_dispatch(job, topic)`: triggers `.github/workflows/omega_cloud_army.yml` on GitHub's
  Ubuntu cloud runners (quant-lab, bounty-radar, research-harvest, or all).
- `cloud_sync()`: downloads the newest cloud run artifacts into `~/.antigem/omega/cloud_sync/`
  so distilled results sit locally on your phone for <5ms recall.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from . import OmegaPaths, ensure_dirs, get_paths
from .errors import swallow as _omega_swallow

CLOUD_REPOS: tuple[str, ...] = (
    "giorgibwork/Absolute-max",
    "giorgibwork/omega-cloud-bots",
    "giorgibwork/polymarket-scout",
)


def _gh_run(args: list[str], timeout_s: int = 20) -> tuple[int, str, str]:
    r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout_s)
    return r.returncode, r.stdout, r.stderr


def cloud_status() -> dict[str, Any]:
    """Query live GitHub Actions cloud runner status across all OMEGA repos."""
    t0 = time.perf_counter()
    repos_out: dict[str, Any] = {}
    for repo in CLOUD_REPOS:
        rc, out, err = _gh_run([
            "run", "list", "-R", repo, "--limit", "3",
            "--json", "databaseId,name,status,conclusion,createdAt,workflowName",
        ])
        if rc == 0 and out.strip():
            try:
                repos_out[repo] = json.loads(out)
            except Exception as _exc:
                _omega_swallow("cloud_status_json", _exc)
                repos_out[repo] = {"error": "json_parse"}
        else:
            repos_out[repo] = {"error": (err or out).strip()[:160]}
    return {"ok": True, "ms": round((time.perf_counter() - t0) * 1000.0, 1), "repos": repos_out}


def cloud_dispatch(
    job: str = "all",
    *,
    topic: str = "AI agent self-improvement benchmarks 2026",
    repo: str = "giorgibwork/Absolute-max",
    workflow: str = "omega_cloud_army.yml",
) -> dict[str, Any]:
    """Dispatch a $0 cloud compute job to GitHub Actions from the phone."""
    t0 = time.perf_counter()
    rc, out, err = _gh_run([
        "workflow", "run", workflow, "-R", repo,
        "-f", f"job={job}",
        "-f", f"research_topic={topic}",
    ])
    return {
        "ok": rc == 0,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "repo": repo,
        "workflow": workflow,
        "job": job,
        "topic": topic,
        "stdout": out.strip()[:200],
        "stderr": err.strip()[:200],
    }


def cloud_sync(*, repo: str = "giorgibwork/Absolute-max", paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Download latest completed omega_cloud_army artifacts into ~/.antigem/omega/cloud_sync/."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    ensure_dirs(p)
    sync_dir = os.path.join(os.path.dirname(p.evolution_db), "cloud_sync")
    os.makedirs(sync_dir, exist_ok=True)
    rc, out, err = _gh_run([
        "run", "list", "-R", repo, "-w", "omega_cloud_army.yml",
        "--status", "completed", "--limit", "1", "--json", "databaseId,conclusion,createdAt",
    ])
    if rc != 0:
        return {"ok": False, "error": err.strip()[:200]}
    runs = json.loads(out or "[]")
    if not runs:
        return {"ok": True, "synced": False, "note": "no completed omega_cloud_army runs yet"}
    run_id = str(runs[0]["databaseId"])
    run_dir = os.path.join(sync_dir, f"run_{run_id}")
    os.makedirs(run_dir, exist_ok=True)
    drc, dout, derr = _gh_run(["run", "download", run_id, "-R", repo, "-D", run_dir], timeout_s=45)
    files = [str(fp) for fp in Path(run_dir).rglob("*") if fp.is_file()]
    return {
        "ok": drc == 0,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "run_id": run_id,
        "conclusion": runs[0].get("conclusion"),
        "sync_dir": run_dir,
        "files_synced": len(files),
        "files": files[:20],
        "error": derr.strip()[:200] if drc != 0 else "",
    }
