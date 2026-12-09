"""OMEGA APEX v12.5 — $0 Cloud Compute Army Remote Control & Auto-Ingest (`omega cloud`).

Controls free-tier GitHub Actions compute matrices straight from your phone (`gh` CLI, $0.00):
- `cloud_status()`: live status of recent cloud runs across Absolute-max, omega-cloud-bots,
  and polymarket-scout.
- `cloud_dispatch(job, topic)`: triggers `.github/workflows/omega_cloud_army.yml` on GitHub's
  Ubuntu cloud runners (quant-lab, bounty-radar, research-harvest, ci, or all).
- `cloud_sync(ingest=True)`: downloads the newest completed cloud artifacts into
  `~/.antigem/omega/cloud_sync/` AND automatically ingests:
    1. `bounty_radar.json` -> `~/.antigem/omega/bounty_radar.json`
    2. `polymarket_edges.json` -> merges into `~/.antigem/omega/quant_lab_latest.json`
    3. `research_harvest.json` -> ingests harvested pages into `omega_corpus.db`
    4. Refreshes Personal Palantir (`palantir.db`) with cloud-synced reports for <10ms local recall!
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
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


def _ingest_synced_artifacts(run_dir: str, paths: OmegaPaths) -> dict[str, Any]:
    """Ingest downloaded cloud JSON artifacts into local omega stores + corpus + Palantir."""
    ingested: dict[str, Any] = {"bounty_radar": False, "quant_edges": False, "corpus_docs": 0, "palantir_synced": False}
    omega_dir = os.path.dirname(paths.evolution_db)
    rpath = Path(run_dir)

    # 1. Bounty radar
    for bf in rpath.rglob("bounty_radar.json"):
        try:
            data = json.loads(bf.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("top_bounties") is not None:
                data["synced_from_cloud"] = True
                atomic_json_write(os.path.join(omega_dir, "bounty_radar.json"), data)
                ingested["bounty_radar"] = True
                ingested["bounties_count"] = len(data.get("top_bounties") or [])
        except Exception as _exc:
            _omega_swallow("cloud_ingest_bounty", _exc)

    # 2. Polymarket edges -> merge into quant_lab_latest.json
    for qf in rpath.rglob("polymarket_edges.json"):
        try:
            pdata = json.loads(qf.read_text(encoding="utf-8"))
            ql_path = os.path.join(omega_dir, "quant_lab_latest.json")
            cur = json.loads(Path(ql_path).read_text(encoding="utf-8")) if os.path.isfile(ql_path) else {"ok": True}
            cur["polymarket_edges_cloud"] = pdata
            cur["cloud_sync_ts"] = int(time.time())
            atomic_json_write(ql_path, cur)
            ingested["quant_edges"] = True
            ingested["poly_arbs"] = len(pdata.get("arb_candidates") or [])
        except Exception as _exc:
            _omega_swallow("cloud_ingest_quant", _exc)

    # 3. Research harvest -> omega_corpus.db (exact _corpus_conn leaf!)
    for rf in rpath.rglob("research_harvest.json"):
        try:
            rdata = json.loads(rf.read_text(encoding="utf-8"))
            items = rdata.get("items") or []
            if items:
                from .corpus_store import corpus_connect
                cdb = os.path.join(os.path.dirname(paths.vault_db), "omega_corpus.db")
                con = corpus_connect(cdb)
                now = int(time.time())
                seen_n = 0
                inserted_n = 0
                for it in items[:100]:
                    url = str(it.get("url") or "").strip()
                    title = str(it.get("title") or "").strip()
                    snip = str(it.get("snippet") or it.get("summary") or "").strip()
                    lane = str(it.get("lane") or "cloud_army")[:40]
                    if not url or not title:
                        continue
                    seen_n += 1
                    cur = con.execute(
                        """
                        INSERT OR IGNORE INTO docs(url, source, title, published, text, fetched_at, lane)
                        VALUES (?, ?, ?, '', ?, ?, ?)
                        """,
                        (url[:400], str(it.get("source") or "cloud_harvest")[:80], title[:240], snip[:4000] or title[:240], now, lane),
                    )
                    if cur.rowcount > 0:
                        inserted_n += 1
                con.commit()
                con.close()
                ingested["corpus_docs"] += seen_n
                ingested["corpus_docs_new"] = ingested.get("corpus_docs_new", 0) + inserted_n
        except Exception as _exc:
            _omega_swallow("cloud_ingest_corpus", _exc)

    # 3b. Cloud bounty-verify test reports -> bounty_queue/<id>/cloud_test_report.json
    for tf in rpath.rglob("cloud_test_report.json"):
        try:
            tdata = json.loads(tf.read_text(encoding="utf-8"))
            safe_id = str(tdata.get("safe_id") or "").strip()
            if safe_id:
                qdir = os.path.join(omega_dir, "bounty_queue", safe_id)
                os.makedirs(qdir, exist_ok=True)
                atomic_json_write(os.path.join(qdir, "cloud_test_report.json"), tdata)
                ingested["bounty_verify_synced"] = safe_id
        except Exception as _exc:
            _omega_swallow("cloud_ingest_bounty_verify", _exc)

    # 3c. Cloud Playwright Visual QA screenshots + report -> ~/.antigem/omega/visual_qa/
    for vf in rpath.rglob("visual_qa_report.json"):
        try:
            import shutil
            vdata = json.loads(vf.read_text(encoding="utf-8"))
            vdir = os.path.join(omega_dir, "visual_qa")
            os.makedirs(vdir, exist_ok=True)
            copied_pngs: list[str] = []
            for png in vf.parent.glob("*.png"):
                dst = os.path.join(vdir, png.name)
                shutil.copy2(str(png), dst)
                copied_pngs.append(dst)
            vdata["local_screenshots"] = copied_pngs
            atomic_json_write(os.path.join(vdir, "visual_qa_latest.json"), vdata)
            ingested["visual_qa_synced"] = True
            ingested["visual_qa_screenshots"] = copied_pngs
        except Exception as _exc:
            _omega_swallow("cloud_ingest_visual_qa", _exc)

    # 3d. Cloud cashflow-radar -> local cashflow.db + Obsidian UK_10K_MISSION.md
    for cf in rpath.rglob("cashflow_radar.json"):
        try:
            cdata = json.loads(cf.read_text(encoding="utf-8"))
            from .cashflow_os import ingest_cloud_cashflow
            ci = ingest_cloud_cashflow(cdata, paths=paths)
            ingested["cashflow_synced"] = bool(ci.get("ok"))
            ingested["cashflow_opps"] = int(ci.get("ingested") or 0)
        except Exception as _exc:
            _omega_swallow("cloud_ingest_cashflow", _exc)

    # 4. Trigger Palantir incremental sync so cloud reports become queryable in <10ms
    try:
        from .palantir import sync_palantir
        pr = sync_palantir(include_obsidian=False, paths=paths)
        ingested["palantir_synced"] = bool(pr.get("ok"))
    except Exception as _exc:
        _omega_swallow("cloud_ingest_palantir", _exc)

    return ingested


def cloud_sync(*, repo: str = "giorgibwork/Absolute-max", ingest: bool = True, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Download latest completed omega_cloud_army artifacts & auto-ingest into local OMEGA DBs."""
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
    # Skip re-download if already downloaded
    existing_files = [str(fp) for fp in Path(run_dir).rglob("*") if fp.is_file()]
    drc, derr = 0, ""
    if not existing_files:
        drc, _, derr = _gh_run(["run", "download", run_id, "-R", repo, "-D", run_dir], timeout_s=45)
    files = [str(fp) for fp in Path(run_dir).rglob("*") if fp.is_file()]
    ingested = _ingest_synced_artifacts(run_dir, p) if (ingest and drc == 0 and files) else {}
    return {
        "ok": drc == 0,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "run_id": run_id,
        "conclusion": runs[0].get("conclusion"),
        "sync_dir": run_dir,
        "files_synced": len(files),
        "files": files[:20],
        "ingested": ingested,
        "error": derr.strip()[:200] if drc != 0 else "",
    }
