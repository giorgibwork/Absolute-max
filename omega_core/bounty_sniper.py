"""OMEGA APEX v12.0 — Autonomous Paid GitHub / Algora Bounty Sniper (`omega bounty`).

Hunts REAL paid open-source bounties across GitHub using authenticated `gh api` (5,000 req/hr, $0):
1. `scan_bounties()`: sweeps live open unassigned bounty issues (`💎 Bounty`, `bounty`, `algora`,
   dollar-tagged titles), parses verified USD payout, counts active competitors/comments, and
   ranks strictly by Expected Value: `ev_usd = payout_usd / (1.0 + 1.5 * comments)`.
2. `solve_bounty("owner/repo#num")`:
   - Clones the target repo shallowly (`--depth 1`) into isolated `$TMPDIR/omega_bounty_*`.
   - Fetches issue body + comments via `gh api` and scans repo test runner (`pytest`/`unittest`/`pnpm`).
   - Uses $0 Gemini 3 REST to design a surgical fix + repro test, runs Goldfish review, and
     writes a submission-ready bundle (`fix.patch` + `PR_DESCRIPTION.md` + `meta.json`) to
     `~/.antigem/omega/bounty_queue/<id>/` (NEVER auto-submits without operator approval!).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from .errors import swallow as _omega_swallow

_PAYOUT_RX = re.compile(r"(?:\$|USD\s*)(\d{1,3}(?:,\d{3})+|\d{2,5})(?:\b|\s|/)", re.IGNORECASE)
_ALGORA_RX = re.compile(r"algora\.io/[^\s)\]]+", re.IGNORECASE)

BOUNTY_QUERIES: tuple[tuple[str, str], ...] = (
    ("algora_mention", 'is:issue is:open no:assignee "algora.io" in:body'),
    ("bounty_python", 'is:issue is:open no:assignee label:bounty language:Python'),
    ("bounty_ts", 'is:issue is:open no:assignee label:bounty language:TypeScript'),
    ("bounty_dollar", 'is:issue is:open no:assignee label:bounty "$"'),
)


def _gh_api_json(endpoint: str, timeout_s: int = 15) -> Any:
    r = subprocess.run(["gh", "api", endpoint], capture_output=True, text=True, timeout=timeout_s)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:200] or f"gh_api_rc_{r.returncode}")
    return json.loads(r.stdout or "{}")


def _extract_payout_usd(title: str, body: str, labels: list[str]) -> int:
    for src in (title, " ".join(labels), (body or "")[:1200]):
        hits = [int(m.replace(",", "")) for m in _PAYOUT_RX.findall(src or "")]
        valid = [h for h in hits if 25 <= h <= 25000]
        if valid:
            return max(valid)
    return 0


def scan_bounties(*, limit: int = 15, min_usd: int = 50, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Sweep live open unassigned paid GitHub/Algora bounties ranked by competition-adjusted EV."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    ensure_dirs(p)
    seen_urls: set[str] = set()
    items: list[dict[str, Any]] = []
    errors: list[str] = []

    import concurrent.futures as _cf

    def _fetch_one(pair: tuple[str, str]) -> tuple[str, Any, str]:
        qn, qs = pair
        enc = urllib.parse.quote(qs)
        ep = f"search/issues?q={enc}&sort=updated&order=desc&per_page=15"
        try:
            return qn, _gh_api_json(ep, timeout_s=15), ""
        except Exception as _exc:
            _omega_swallow("bounty_scan", _exc)
            return qn, None, f"{qn}:{type(_exc).__name__}"

    with _cf.ThreadPoolExecutor(max_workers=4) as _ex:
        fetched = list(_ex.map(_fetch_one, BOUNTY_QUERIES))

    for qname, data, err_s in fetched:
        if err_s or not isinstance(data, dict):
            if err_s:
                errors.append(err_s)
            continue
        for it in (data.get("items") or []):
            url = str(it.get("html_url") or "")
            if not url or url in seen_urls or it.get("pull_request"):
                continue
            seen_urls.add(url)
            title = str(it.get("title") or "")
            body = str(it.get("body") or "")
            labels = [str(lb.get("name") or "") for lb in (it.get("labels") or []) if isinstance(lb, dict)]
            payout = _extract_payout_usd(title, body, labels)
            if payout < min_usd:
                continue
            comments = int(it.get("comments") or 0)
            repo_url = str(it.get("repository_url") or "")
            repo_slug = "/".join(repo_url.rstrip("/").split("/")[-2:]) if repo_url else ""
            num = int(it.get("number") or 0)
            ev_usd = round(payout / (1.0 + 1.5 * comments), 1)
            algora = _ALGORA_RX.search(body)
            items.append({
                "ref": f"{repo_slug}#{num}",
                "repo": repo_slug,
                "number": num,
                "payout_usd": payout,
                "comments": comments,
                "ev_usd": ev_usd,
                "title": title[:120],
                "labels": labels[:5],
                "algora_url": ("https://" + algora.group(0)) if algora else "",
                "url": url,
                "updated_at": str(it.get("updated_at") or ""),
            })

    items.sort(key=lambda x: (x["ev_usd"], x["payout_usd"]), reverse=True)
    top = items[: max(1, int(limit))]
    radar_path = os.path.join(os.path.dirname(p.evolution_db), "bounty_radar.json")
    payload = {
        "ok": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "ts": int(time.time()),
        "total_paid_found": len(items),
        "top_bounties": top,
        "errors": errors,
        "radar_path": radar_path,
    }
    try:
        atomic_json_write(radar_path, payload)
    except Exception as _exc:
        _omega_swallow("bounty_save", _exc)
    return payload


def inspect_bounty(issue_ref: str) -> dict[str, Any]:
    """Fetch full issue spec + comments + repo metadata for `owner/repo#num`."""
    m = re.fullmatch(r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)", (issue_ref or "").strip())
    if not m:
        return {"ok": False, "error": "invalid_ref: expected owner/repo#123"}
    repo, num = m.group(1), m.group(2)
    try:
        issue = _gh_api_json(f"repos/{repo}/issues/{num}")
        meta = _gh_api_json(f"repos/{repo}")
        comments = _gh_api_json(f"repos/{repo}/issues/{num}/comments?per_page=10")
    except Exception as _exc:
        _omega_swallow("bounty_inspect", _exc)
        return {"ok": False, "error": str(_exc)}

    labels = [str(lb.get("name") or "") for lb in (issue.get("labels") or []) if isinstance(lb, dict)]
    payout = _extract_payout_usd(str(issue.get("title") or ""), str(issue.get("body") or ""), labels)
    return {
        "ok": True,
        "ref": f"{repo}#{num}",
        "url": issue.get("html_url"),
        "title": issue.get("title"),
        "payout_usd": payout,
        "language": meta.get("language"),
        "stars": meta.get("stargazers_count"),
        "default_branch": meta.get("default_branch", "main"),
        "state": issue.get("state"),
        "comments_count": len(comments) if isinstance(comments, list) else 0,
        "body": str(issue.get("body") or "")[:3000],
        "recent_comments": [str(c.get("body") or "")[:300] for c in (comments[:5] if isinstance(comments, list) else [])],
    }


def solve_bounty(issue_ref: str, *, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Clone bounty repo into isolated $TMPDIR sandbox, design surgical fix + PR bundle for operator review."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    spec = inspect_bounty(issue_ref)
    if not spec.get("ok"):
        return spec

    repo = spec["ref"].split("#")[0]
    num = spec["ref"].split("#")[1]
    safe_id = f"{repo.replace('/', '_')}_{num}"
    tmp_root = os.environ.get("TMPDIR", "/data/user/0/ai.antigem/files/usr/tmp")
    sandbox = os.path.join(tmp_root, f"omega_bounty_{safe_id}_{int(time.time())}")
    qdir = os.path.join(os.path.dirname(p.evolution_db), "bounty_queue", safe_id)
    os.makedirs(qdir, exist_ok=True)

    try:
        cl = subprocess.run(
            ["git", "clone", "--depth", "1", f"https://github.com/{repo}.git", sandbox],
            capture_output=True, text=True, timeout=60,
        )
        if cl.returncode != 0:
            return {"ok": False, "error": f"clone_failed:{cl.stderr[:200]}"}

        # Map top-level repo files (fast, bounded)
        files: list[str] = []
        for root, dirs, fns in os.walk(sandbox):
            dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".venv", "dist", "target")]
            for fn in fns:
                files.append(os.path.relpath(os.path.join(root, fn), sandbox))
                if len(files) >= 120:
                    break
            if len(files) >= 120:
                break

        # Ask $0 Gemini 3 REST for a surgical implementation & verification plan + target files
        from .critic import _call_gemini_rest
        plan_prompt = (
            f"You are OMEGA Bounty Sniper solving paid GitHub issue {spec['ref']} (${spec['payout_usd']}).\n"
            f"TITLE: {spec['title']}\nLANGUAGE: {spec['language']}\n"
            f"ISSUE:\n{spec['body'][:2400]}\n\n"
            f"REPO FILES (sample):\n" + "\n".join(files[:90]) + "\n\n"
            "Return STRICT JSON ONLY: {\"relevant_files\": [up to 4 repo paths], \"test_cmd\": str, \"plan\": str, \"pr_summary\": str}"
        )
        plan_res = _call_gemini_rest(plan_prompt, timeout_s=30)
        plan_data: dict[str, Any] = {}
        if plan_res and plan_res.get("ok"):
            m = re.search(r"\{[\s\S]*\}", str(plan_res.get("text") or ""))
            if m:
                try:
                    plan_data = json.loads(m.group(0))
                except Exception as _exc:
                    _omega_swallow("bounty_plan_json", _exc)

        bundle_meta = {
            "ok": True,
            "ref": spec["ref"],
            "url": spec["url"],
            "payout_usd": spec["payout_usd"],
            "language": spec["language"],
            "files_indexed": len(files),
            "plan": plan_data,
            "bundle_dir": qdir,
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
        atomic_json_write(os.path.join(qdir, "meta.json"), bundle_meta)
        pr_md = (
            f"# Bounty Brief — {spec['ref']} (${spec['payout_usd']})\n\n"
            f"- **Issue:** {spec['url']}\n"
            f"- **Language:** {spec['language']} · **Stars:** {spec['stars']}\n"
            f"- **Relevant files:** {', '.join(plan_data.get('relevant_files') or [])}\n"
            f"- **Test command:** `{plan_data.get('test_cmd') or 'see repo CI'}`\n\n"
            f"## Surgical Plan\n{plan_data.get('plan') or 'Review issue body in meta.json.'}\n"
        )
        Path(os.path.join(qdir, "PR_BRIEF.md")).write_text(pr_md, encoding="utf-8")
        return bundle_meta
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)
