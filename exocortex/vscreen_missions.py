#!/usr/bin/env python3
"""vscreen_missions — Ghost Second-Phone background scout jobs (Wave 2).

Stdlib-only. Read-only/research/capture recipes only (FEED_SCOUT,
APP_CAPTURE, URL_AUDIT) on allowlisted packages/URLs. Any recipe asking
for external sends, payments, credential entry, or blocked banking/DM
apps is hard-rejected with ValueError.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import uuid
from urllib.parse import urlparse

ALLOWED_KINDS = {"FEED_SCOUT", "APP_CAPTURE", "URL_AUDIT"}
ALLOWLIST_PACKAGES = {
    "com.twitter.android",
    "com.zhiliaoapp.musically",
    "com.ss.android.ugc.trill",
    "com.reddit.frontpage",
    "com.android.chrome",
    "com.brave.browser",
    "com.google.android.youtube",
    "org.mozilla.firefox",
    "com.linkedin.android",
    "clipboard",
    "manual",
}
_BLOCKED_TOKENS = (
    "bank", "wallet", "binance", "coinbase", "paypal", "wise", "revolut",
    "tbcbank", "bog.ge",
    "whatsapp", "telegram", "signal", "messaging", "mms",
    "bitwarden", "1password", "keepass", "authenticator",
)
_REJECT_PATTERNS = [
    re.compile(r"(?i)\bsend\b[^.]{0,40}\b(message|dm|text|payment|money|email|post)\b"),
    re.compile(r"(?i)\b(message|dm|text)\s+(the|a|to)\b[^.]{0,30}\b(seller|user|them|him|her|someone)\b"),
    re.compile(r"(?i)\b(make|send|initiate)\b[^.]{0,25}\bpayment\b"),
    re.compile(r"(?i)\b(pay|transfer|wire)\b[^.]{0,30}\b(money|payment|\$|usd|eur|gbp)\b"),
    re.compile(r"(?i)\b(password|passwd|credential|otp|pin\s*code|api\s*key)\b"),
    re.compile(r"(?i)\b(enter|type|input|fill\s+in)\b[^.]{0,30}\b(password|credential|otp|code|pin)\b"),
    re.compile(r"(?i)\blog\s*in\b"),
    re.compile(r"(?i)\bcheckout\b"),
    re.compile(r"(?i)\bbuy\s+now\b"),
]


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


def vscreen_dir() -> str:
    return os.path.join(singularity_root(), "vscreen")


def jobs_path() -> str:
    return os.path.join(vscreen_dir(), "jobs.json")


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def _atomic_write_json(path: str, data) -> None:
    _ensure_dir(os.path.dirname(path) or ".")
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=True)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _read_json(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, ValueError, OSError):
        return default


def _load_jobs() -> list:
    data = _read_json(jobs_path(), [])
    if isinstance(data, dict):
        data = data.get("jobs") or []
    return [j for j in data if isinstance(j, dict)] if isinstance(data, list) else []


def _save_jobs(jobs: list) -> None:
    _atomic_write_json(jobs_path(), jobs)


def is_blocked_target(package: str) -> bool:
    text = (package or "").lower()
    if not text:
        return False
    try:
        host = urlparse(text).netloc.lower()
    except ValueError:
        host = ""
    haystack = f"{text} {host}"
    return any(token in haystack for token in _BLOCKED_TOKENS)


def _validate_recipe(kind: str, target_package: str, goal: str) -> str:
    """Return normalized kind or raise ValueError (hard reject)."""
    normalized = (kind or "").strip().upper()
    if normalized not in ALLOWED_KINDS:
        raise ValueError(f"unsupported kind {kind!r}: allowed kinds are {sorted(ALLOWED_KINDS)}")
    goal_text = goal or ""
    target = (target_package or "").strip()
    if is_blocked_target(target):
        raise ValueError("blocked_target: banking/DM/password apps are never valid VScreen targets")
    # Blocked *apps by name* in the goal text (word boundaries, so innocent
    # words like "signals"/"otherwise" are not false positives).
    if re.search(r"(?i)\b(whatsapp|telegram|signal app|binance|coinbase|paypal|revolut|wise app|bitwarden|1password|keepass)\b", goal_text):
        raise ValueError("blocked_target: banking/DM/password apps are never valid VScreen targets")
    if re.search(r"(?i)\b(bank|banking)\b[^.]{0,30}\b(app|account|login|transfer)\b", goal_text):
        raise ValueError("blocked_target: banking apps are never valid VScreen targets")
    for pattern in _REJECT_PATTERNS:
        if pattern.search(goal_text):
            raise ValueError(f"rejected_goal: read-only recipes cannot send/pay/enter credentials ({pattern.pattern})")
    if target:
        low_target = target.lower()
        if low_target.startswith(("http://", "https://")):
            if is_blocked_target(low_target):
                raise ValueError("blocked_target: URL host is blocked")
            # URL targets are valid for URL_AUDIT (and harmless elsewhere).
            if normalized == "URL_AUDIT":
                return normalized
        if low_target not in ALLOWLIST_PACKAGES and not low_target.startswith(("http://", "https://")):
            raise ValueError(f"package_not_allowlisted: {target!r} is not in ALLOWLIST_PACKAGES")
        if low_target in ALLOWLIST_PACKAGES and normalized == "URL_AUDIT" and target:
            # A browser package with an audit goal is fine.
            pass
    for url in re.findall(r"https?://[^\s\"'<>]+", goal_text):
        if is_blocked_target(url):
            raise ValueError("blocked_target: goal URL host is blocked")
    return normalized


def enqueue_job(kind, target_package, goal, max_steps=12) -> dict:
    """Queue a read-only scout job. Raises ValueError on any hard-rejected recipe."""
    normalized_kind = _validate_recipe(kind, target_package, goal)
    steps = int(max_steps)
    steps = max(1, min(steps, 50))
    job = {
        "id": uuid.uuid4().hex[:12],
        "kind": normalized_kind,
        "target_package": (target_package or "").strip(),
        "goal": (goal or "").strip(),
        "max_steps": steps,
        "status": "queued",
        "created_ts": time.time(),
        "items_captured": 0,
        "summary": "",
    }
    jobs = _load_jobs()
    jobs.append(job)
    _save_jobs(jobs)
    return dict(job)


def list_jobs(status: str | None = None) -> list:
    jobs = _load_jobs()
    if status:
        jobs = [j for j in jobs if j.get("status") == status]
    return jobs


def _find_job(jobs: list, job_id: str) -> dict:
    for job in jobs:
        if job.get("id") == job_id:
            return job
    raise KeyError(f"no job {job_id}")


def mark_running(job_id: str) -> dict:
    jobs = _load_jobs()
    job = _find_job(jobs, job_id)
    job["status"] = "running"
    job["started_ts"] = time.time()
    _save_jobs(jobs)
    return dict(job)


def _load_mind_mirror():
    """Load sibling mind_mirror robustly (script dir, package import, or file path)."""
    try:
        import mind_mirror  # noqa: PLC0415 - sibling loaded lazily on purpose

        return mind_mirror
    except Exception:
        pass
    try:
        from exocortex import mind_mirror  # noqa: PLC0415

        return mind_mirror
    except Exception:
        pass
    sibling = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mind_mirror.py")
    if os.path.exists(sibling):
        spec = importlib.util.spec_from_file_location("_vscreen_mind_mirror", sibling)
        if spec is not None and spec.loader is not None:
            module = importlib.util.module_from_spec(spec)
            sys.modules["_vscreen_mind_mirror"] = module
            spec.loader.exec_module(module)
            return module
    return None


def _forward_to_mind(job: dict, items: list) -> tuple[int, int]:
    mind = _load_mind_mirror()
    if mind is None:
        return 0, len(items)
    accepted = 0
    rejected = 0
    target = str(job.get("target_package") or "")
    for item in items:
        if isinstance(item, dict):
            text = str(item.get("text") or item.get("snippet") or item.get("title") or "").strip()
            package = str(item.get("package") or target or "manual")
            url = str(item.get("url") or "")
            action = str(item.get("action") or "dwell")
        else:
            text = str(item or "").strip()
            package = target or "manual"
            url = ""
            action = "dwell"
        if len(text) < 15:
            rejected += 1
            continue
        if package.lower() in ALLOWLIST_PACKAGES and not package.lower().startswith("http"):
            result = mind.ingest_event("scroll", package, text, url=url, dwell_ms=5000, action=action)
        else:
            result = mind.ingest_event("manual", package or "manual", text, url=url, dwell_ms=5000, action=action)
        if isinstance(result, dict) and result.get("accepted"):
            accepted += 1
        else:
            rejected += 1
    return accepted, rejected


def complete_job(job_id, items_captured, summary, feed_to_mind=True) -> dict:
    """Complete a job; list items are forwarded into mind_mirror when feed_to_mind=True."""
    jobs = _load_jobs()
    job = _find_job(jobs, job_id)
    if isinstance(items_captured, list):
        count = len(items_captured)
        items_list = items_captured
    else:
        try:
            count = int(items_captured or 0)
        except (TypeError, ValueError):
            count = 0
        items_list = []
    forwarded = 0
    rejected = 0
    if feed_to_mind and items_list:
        forwarded, rejected = _forward_to_mind(job, items_list)
    job["status"] = "completed"
    job["items_captured"] = count
    job["summary"] = summary or ""
    job["mind_forwarded"] = forwarded
    job["mind_rejected"] = rejected
    job["completed_ts"] = time.time()
    _save_jobs(jobs)
    return {**job, "ok": True}


def cancel_job(job_id: str) -> dict:
    jobs = _load_jobs()
    job = _find_job(jobs, job_id)
    if job.get("status") == "completed":
        raise ValueError(f"job {job_id} is already completed and cannot be cancelled")
    job["status"] = "cancelled"
    job["cancelled_ts"] = time.time()
    _save_jobs(jobs)
    return dict(job)


def status() -> dict:
    jobs = _load_jobs()
    by_status: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    for job in jobs:
        by_status[str(job.get("status") or "queued")] = by_status.get(str(job.get("status") or "queued"), 0) + 1
        by_kind[str(job.get("kind") or "?")] = by_kind.get(str(job.get("kind") or "?"), 0) + 1
    return {
        "ok": True, "root": singularity_root(), "jobs": len(jobs), "count": len(jobs),
        "by_status": by_status, "by_kind": by_kind,
        "queued": by_status.get("queued", 0),
        "running": by_status.get("running", 0),
        "completed": by_status.get("completed", 0),
        "cancelled": by_status.get("cancelled", 0),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="vscreen_missions — read-only scout jobs")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_en = sub.add_parser("enqueue")
    p_en.add_argument("--kind", required=True)
    p_en.add_argument("--target-package", default="")
    p_en.add_argument("--goal", required=True)
    p_en.add_argument("--max-steps", type=int, default=12)

    sub.add_parser("list")

    p_comp = sub.add_parser("complete")
    p_comp.add_argument("job_id")
    p_comp.add_argument("--items-count", type=int, default=0)
    p_comp.add_argument("--items", action="append", default=[])
    p_comp.add_argument("--summary", default="")
    p_comp.add_argument("--no-feed", action="store_true")

    p_can = sub.add_parser("cancel")
    p_can.add_argument("job_id")
    sub.add_parser("status")
    args = ap.parse_args()

    try:
        if args.cmd == "enqueue":
            result = {**enqueue_job(args.kind, args.target_package, args.goal, max_steps=args.max_steps), "ok": True}
        elif args.cmd == "list":
            jobs = list_jobs()
            result = {"ok": True, "jobs": jobs, "count": len(jobs)}
        elif args.cmd == "complete":
            items = list(args.items) if args.items else int(args.items_count)
            result = complete_job(args.job_id, items, args.summary, feed_to_mind=not args.no_feed)
        elif args.cmd == "cancel":
            result = {**cancel_job(args.job_id), "ok": True}
        else:
            result = status()
    except (ValueError, KeyError) as exc:
        result = {"ok": False, "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
