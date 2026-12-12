"""OMEGA Execution-Contract Gate (Code Ownership, Non-Consensus Ingestion, Before/After Receipts).

Replaces prose-policing hook bloat with 3 deterministic, $0.00 stdlib primitives:
1. Transactional Code Ownership: py_compile check on dirty .py files + recoverable
   quarantine patch (and opt-in auto-revert via OMEGA_AUTO_REVERT_BROKEN=1) so broken
   unverified edits never silently sit on main.
2. Structural Non-Consensus Filter: drops generic SEO/blog domains and stale >3yr items
   at data-ingestion time and enforces >=2 orthogonal source lanes.
3. Benchmark-Delta & Radical Subtraction Receipt: machine-checked before/after metrics.
"""
from __future__ import annotations

import datetime
import json
import os
import py_compile
import re
import subprocess
import time
import urllib.parse
from typing import Any

SEO_BLOG_DOMAINS = frozenset({
    "medium.com",
    "towardsdatascience.com",
    "geeksforgeeks.org",
    "w3schools.com",
    "makeuseof.com",
    "howtogeek.com",
    "lifewire.com",
    "techradar.com",
    "tomsguide.com",
    "zapier.com",
    "hubspot.com",
    "forbes.com",
})

_PRIMARY_CODE_DOMAINS = ("github.com", "gitlab.com", "android.googlesource.com", "kernel.org", "chromium.googlesource.com", "docs.python.org")
_CN_RU_DOMAINS = ("v2ex.com", "juejin.cn", "zhihu.com", "habr.com", "csdn.net", "gitee.com", "cnblogs.com")
_PAPER_DOMAINS = ("arxiv.org", "huggingface.co", "openreview.net", "aclanthology.org", "dl.acm.org")
_YEAR_RX = re.compile(r"\b(20\d{2})\b")


def _git(repo_root: str, args: list[str], timeout: float = 5.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["git", "-C", repo_root, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return 1, "", f"{type(exc).__name__}: {exc}"


def list_dirty_files(repo_root: str) -> list[str]:
    """Return repo-relative paths of modified or untracked files."""
    rc, out, _ = _git(repo_root, ["status", "--porcelain"])
    if rc != 0:
        return []
    files: list[str] = []
    for line in out.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip()
        path = path.strip('"')
        if path:
            files.append(path)
    return files


def py_compile_dirty(repo_root: str, files: list[str] | None = None) -> dict[str, Any]:
    """Deterministically syntax-check all modified/specified .py files (<10ms typical)."""
    t0 = time.perf_counter()
    targets = files if files is not None else list_dirty_files(repo_root)
    py_targets = [f for f in targets if f.endswith(".py")]
    errors: list[dict[str, str]] = []
    checked: list[str] = []

    for rel in py_targets:
        full = rel if os.path.isabs(rel) else os.path.join(repo_root, rel)
        if not os.path.isfile(full):
            continue
        checked.append(rel)
        try:
            py_compile.compile(full, doraise=True)
        except py_compile.PyCompileError as exc:
            errors.append({"file": rel, "error": str(exc.msg)})
        except Exception as exc:
            errors.append({"file": rel, "error": f"{type(exc).__name__}: {exc}"})

    return {
        "ok": len(errors) == 0,
        "checked": checked,
        "errors": errors,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def quarantine_dirty_edits(
    repo_root: str,
    state_dir: str,
    conv_id: str,
    reason: str,
    *,
    restore: bool | None = None,
) -> dict[str, Any]:
    """Snapshot dirty git diff into state_dir/quarantine/ so broken edits never vanish or silently ship.

    If `restore` is True (or OMEGA_AUTO_REVERT_BROKEN=1 when restore is None), reverts tracked dirty
    files after writing the recoverable .patch file.
    """
    qdir = os.path.join(state_dir, "quarantine")
    os.makedirs(qdir, exist_ok=True)
    ts = int(time.time())
    safe_cid = re.sub(r"[^a-zA-Z0-9_-]", "", conv_id or "default")[:32] or "default"

    dirty = list_dirty_files(repo_root)
    rc_diff, diff_txt, _ = _git(repo_root, ["diff", "HEAD"])
    patch_path = os.path.join(qdir, f"{ts}_{safe_cid}.patch")
    receipt_path = os.path.join(qdir, f"{ts}_{safe_cid}.json")

    if rc_diff == 0 and diff_txt:
        with open(patch_path, "w", encoding="utf-8") as f:
            f.write(diff_txt)
    else:
        patch_path = ""

    should_restore = (
        restore
        if restore is not None
        else os.environ.get("OMEGA_AUTO_REVERT_BROKEN", "0") == "1"
    )
    reverted = False
    if should_restore and patch_path:
        rc_co, _, _ = _git(repo_root, ["checkout", "--", "."])
        reverted = rc_co == 0

    receipt = {
        "ts": ts,
        "conv_id": safe_cid,
        "reason": reason[:300],
        "dirty_files": dirty[:50],
        "patch_path": patch_path,
        "reverted": reverted,
    }
    with open(receipt_path, "w", encoding="utf-8") as f:
        json.dump(receipt, f, indent=2)
    receipt["receipt_path"] = receipt_path
    return receipt


def _classify_lane(url: str, title: str = "") -> str:
    host = urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")
    low_title = (title or "").lower()
    if any(host == d or host.endswith("." + d) for d in _PRIMARY_CODE_DOMAINS):
        if "/issues" in url or "/pull" in url or "bug" in low_title or "regression" in low_title:
            return "hostile_issues"
        return "primary_code"
    if any(host == d or host.endswith("." + d) for d in _CN_RU_DOMAINS):
        return "cn_ru_alt"
    if any(host == d or host.endswith("." + d) for d in _PAPER_DOMAINS):
        return "papers_specs"
    if "issue" in low_title or "postmortem" in low_title or "benchmark" in low_title:
        return "hostile_issues"
    return "other"


def audit_research_lanes(
    items: list[dict[str, Any]],
    *,
    min_lanes: int = 2,
    max_age_years: int = 3,
    current_year: int | None = None,
) -> dict[str, Any]:
    """Enforce non-consensus at data-ingestion time: drop SEO/blog & stale items, require >=min_lanes."""
    yr_now = current_year or datetime.datetime.now(datetime.UTC).year
    survivors: list[dict[str, Any]] = []
    dropped_seo = 0
    dropped_stale = 0
    lanes: set[str] = set()

    for item in items:
        url = str(item.get("url") or "").strip()
        title = str(item.get("title") or "").strip()
        snippet = str(item.get("snippet") or item.get("text") or "").strip()
        host = urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")

        if any(host == d or host.endswith("." + d) for d in SEO_BLOG_DOMAINS):
            dropped_seo += 1
            continue

        years = [int(y) for y in _YEAR_RX.findall(f"{url} {title} {snippet}")]
        if years and max(years) < (yr_now - max_age_years):
            dropped_stale += 1
            continue

        lane = _classify_lane(url, title)
        lanes.add(lane)
        survivors.append({**item, "lane": lane})

    real_lanes = sorted(l for l in lanes if l != "other")
    ok = len(real_lanes) >= min_lanes and len(survivors) >= min_lanes
    return {
        "ok": ok,
        "status": "OK" if ok else "INSUFFICIENT_SIGNAL",
        "lanes": real_lanes,
        "survivor_count": len(survivors),
        "dropped_seo": dropped_seo,
        "dropped_stale": dropped_stale,
        "survivors": survivors,
    }


def benchmark_receipt(
    metric: str,
    baseline: float,
    after: float,
    *,
    lower_is_better: bool = True,
    net_loc: int = 0,
    tests_passed: bool = False,
) -> dict[str, Any]:
    """Emit a machine-checked Before/After + Radical Subtraction receipt."""
    if baseline <= 0 or after <= 0:
        ratio = 0.0
    else:
        ratio = round((baseline / after) if lower_is_better else (after / baseline), 3)
    improved = (after < baseline) if lower_is_better else (after > baseline)
    radical_subtraction = net_loc < 0 and tests_passed and (improved or abs(after - baseline) <= baseline * 0.02)
    return {
        "metric": metric,
        "baseline": baseline,
        "after": after,
        "delta_x": ratio,
        "improved": improved,
        "net_loc": net_loc,
        "tests_passed": tests_passed,
        "radical_subtraction_win": radical_subtraction,
        "accepted": bool(tests_passed and (improved or radical_subtraction)),
    }
