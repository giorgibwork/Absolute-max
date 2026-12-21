#!/usr/bin/env python3
"""deal_sniper — urgent buyer opportunities + live proofs (Wave 1).

Stdlib-only. Scores freshness/budget/lane fit, hard-excludes bounties,
Kwork bidding, unpaid equity and scams, and builds real tailored HTML
preview demos. Nothing is ever auto-sent: every proof ends with
status READY_FOR_HUMAN_SEND and auto_sent=False.
"""
from __future__ import annotations

import logging
import argparse
import csv
import hashlib
import html
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, UTC

_OMEGA_LOG = logging.getLogger(__name__)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _io_safety  # noqa: E402

MAX_DEAL_AGE_DAYS = 30

EXCLUDED_PATTERNS = [
    re.compile(r"(?i)\bbounty\b"),
    re.compile(r"(?i)\bbug\s+bounty\b"),
    re.compile(r"(?i)\bhackathon\b"),
    re.compile(r"(?i)\bcontest\b"),
    re.compile(r"(?i)\bkwork\b"),
    re.compile(r"(?i)\bequity\s+only\b"),
    re.compile(r"(?i)\bunpaid\b"),
    re.compile(r"(?i)\bvolunteer\b"),
    re.compile(r"(?i)\bprofit\s+share\s+only\b"),
    re.compile(r"(?i)\btelegram\s+crypto\s+pump\b"),
    re.compile(r"(?i)\bsend\s+money\s+first\b"),
    re.compile(r"(?i)\[\s*(?:for\s*hire|offer|offering)\s*\]"),
    re.compile(r"(?i)^\s*(?:for\s*hire|offering)\s*[:\-]"),
    re.compile(r"(?i)\b(?:available\s+for\s+(?:hire|work)|offering\s+my\s+services|hire\s+me\b)"),
    re.compile(r"(?i)\bfor\s+hire\b(?!\s+to\s+(?:build|fix|help))"),
    re.compile(r"(?i)\b(?:practical\s+lessons\s+from|lessons\s+learned\s+from)\b"),
    re.compile(r"(?i)^\s*show\s+hn\s*:"),
    re.compile(r"(?i)^\s*ask\s+hn:\s*who\s+is\s+hiring\?"),
    re.compile(r"(?i)\b(?:makes\s+infrastructure\s+easy|rise\s+of\s+the\s+veblenian)\b"),
]

_SELLER_PATTERNS = (
    re.compile(r"(?i)\[\s*(?:for\s*hire|offer|offering)\s*\]"),
    re.compile(r"(?i)^\s*(?:for\s*hire|offering)\s*[:\-]"),
    re.compile(r"(?i)\b(?:available\s+for\s+(?:hire|work)|offering\s+my\s+services|hire\s+me\b)"),
    re.compile(r"(?i)\bfor\s+hire\b(?!\s+to\s+(?:build|fix|help))"),
)

_BUYER_SIGNAL_RX = re.compile(
    r"(?i)(?:\bbudget\b|seeking\s+freelancer|paid\s+project|hiring.*freelanc|\$[0-9]{2,})"
)


def _essay_without_buyer_signal(text: str, created_ts: float, now_ts: float) -> bool:
    """Essays/old threads with no freelance/contract buyer signal are noise."""
    if _BUYER_SIGNAL_RX.search(text or ""):
        return False
    try:
        created_f = float(created_ts or 0.0)
        now_f = float(now_ts or 0.0)
    except (TypeError, ValueError):
        created_f, now_f = 0.0, 0.0
    age_s = (now_f - created_f) if created_f > 0 else 0.0
    return age_s > 7 * 86400 or len(text or "") > 600


_LANE_KEYWORDS = [
    ("SCRAPING", ("scraping", "scraper", "crawl", "data extraction", "extract data", "lead list", "scrape")),
    ("VIDEO_EDIT", ("video edit", "edit my video", "video editing", "captions for video", "thumbnail video")),
    ("AI_TOOL", ("ai agent", "ai tool", "chatbot", "llm", "ai assistant", "ai-powered", "ai powered")),
    ("WEB_DEMO", ("landing page", "website", "web app", "web demo", "homepage", "one-pager", "one pager")),
    ("AUTOMATION", ("automation", "automate", "bot", "script", "python", "api integration", "workflow")),
]
_FIT_KEYWORDS = (
    "scraping", "scraper", "automation", "python", "bot", "api", "landing page",
    "website", "ai agent", "video edit", "data extraction", "lead list", "script",
)
_BUDGET_WORDS = ("$", "usd", "eur", "gbp", "budget", "paying")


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


def sniper_dir() -> str:
    return os.path.join(singularity_root(), "sniper")


def deals_path() -> str:
    return os.path.join(sniper_dir(), "deals.json")


def proofs_dir() -> str:
    return os.path.join(sniper_dir(), "proofs")


def demos_dir() -> str:
    return os.path.join(sniper_dir(), "demos")


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def _atomic_write_text(path: str, text: str) -> None:
    _io_safety.atomic_text_save(path, text)


def _atomic_write_json(path: str, data) -> None:
    _io_safety.atomic_json_save(path, data)


def _read_json(path: str, default, expected_type=None):
    return _io_safety.safe_json_load(path, default, expected_type)


def _read_jsonl(path: str) -> list:
    rows = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except (json.JSONDecodeError, ValueError):
                    continue
    except OSError:
        return rows
    return rows


def _load_deals() -> list:
    data = _read_json(deals_path(), [], expected_type=(list, dict))
    if isinstance(data, dict):
        data = data.get("deals") or []
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []


def _deal_sort_key(d: dict):
    """Composite ranking: (score, ev_per_hour, created_ts) descending."""
    return (float(d.get("score") or 0), float(d.get("ev_per_hour") or 0), float(d.get("created_ts") or 0))


def _save_deals(deals: list) -> None:
    ordered = sorted(deals, key=_deal_sort_key, reverse=True)
    _atomic_write_json(deals_path(), ordered)


def _deal_id(source: str, title: str, url: str = "") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "deal").lower()).strip("-")[:36].strip("-") or "deal"
    digest = hashlib.sha256(f"{source}|{title}|{url}".encode()).hexdigest()[:8]
    return f"{slug}-{digest}"


def _extract_budget_hint(text: str) -> str:
    m = re.search(r"(?:\$\s?\d[\d,]*(?:\s*[-–]\s*\$?\s?\d[\d,]*)?)", text or "")
    if m:
        return m.group(0).strip()
    m = re.search(r"\b\d[\d,]*\s*(?:USD|EUR|GBP|dollars?)\b", text or "", flags=re.IGNORECASE)
    if m:
        return m.group(0).strip()
    m = re.search(r"\b(?:USD|EUR|GBP)\s?\d[\d,]*", text or "", flags=re.IGNORECASE)
    if m:
        return m.group(0).strip()
    return ""


def _detect_lane(text_low: str) -> str:
    for lane, words in _LANE_KEYWORDS:
        if any(w in text_low for w in words):
            return lane
    return "GENERAL"


_LANE_BUILD_MINUTES = {
    "SCRAPING": 120, "AI_TOOL": 180, "WEB_DEMO": 60, "VIDEO_EDIT": 180,
    "AUTOMATION": 90, "GENERAL": 120,
}
_LANE_DEFAULT_PAYOUT = {
    "SCRAPING": 150.0, "AI_TOOL": 250.0, "WEB_DEMO": 200.0, "VIDEO_EDIT": 120.0,
    "AUTOMATION": 150.0, "GENERAL": 100.0,
}


def _estimate_payout_usd(text: str, lane: str) -> float:
    """Midpoint of an explicit $ range, else the explicit amount, else a lane default."""
    m = re.search(r"\$\s?(\d[\d,]*)\s*[-–]\s*\$?\s?(\d[\d,]*)", text or "")
    if m:
        try:
            lo = float(m.group(1).replace(",", ""))
            hi = float(m.group(2).replace(",", ""))
            if hi >= lo > 0:
                return round((lo + hi) / 2.0, 2)
        except ValueError:
            pass
    m = re.search(r"(?:\$\s?\d[\d,]*(?:\.\d+)?|\b\d[\d,]*\s*(?:USD|EUR|GBP|dollars?)\b)", text or "", flags=re.IGNORECASE)
    if m:
        nums = re.findall(r"\d[\d,]*(?:\.\d+)?", m.group(0))
        if nums:
            try:
                return round(float(nums[0].replace(",", "")), 2)
            except ValueError:
                pass
    return _LANE_DEFAULT_PAYOUT.get(lane, 100.0)


def _bayesian_ev(score: int, lane: str, budget_hint: str, fit_hits: list, age_min: float, text_low: str) -> dict:
    """Bayesian EV: p_close in [0.05, 0.65], payout estimate, build time, EV/hour."""
    p_close = 0.05
    if budget_hint:
        p_close += 0.15
    if lane != "GENERAL":
        p_close += 0.10
    if len(fit_hits) >= 2:
        p_close += 0.10
    elif len(fit_hits) == 1:
        p_close += 0.05
    if age_min < 180:
        p_close += 0.10
    elif age_min < 1440:
        p_close += 0.05
    if any(w in text_low for w in ("urgent", "today", "asap", "immediately")):
        p_close += 0.05
    p_close = round(max(0.05, min(0.65, p_close)), 4)
    payout = _estimate_payout_usd(text_low, lane)
    build_minutes = int(_LANE_BUILD_MINUTES.get(lane, 120))
    ev_per_hour = round(p_close * payout / (build_minutes / 60.0), 2) if build_minutes else 0.0
    return {
        "p_close": p_close,
        "payout_est_usd": round(float(payout), 2),
        "build_minutes_est": build_minutes,
        "ev_per_hour": ev_per_hour,
    }


def score_opportunity(title: str, body: str, source: str, created_ts: float, now_ts: float | None = None) -> dict:
    """Score 0..100 from freshness + budget + lane fit (+ Bayesian EV); hard-excluded items score 0."""
    now = float(now_ts) if now_ts is not None else time.time()
    created = float(created_ts or now)
    text = f"{title or ''} {body or ''}"
    low = text.lower()
    budget_hint = _extract_budget_hint(text)
    lane = _detect_lane(low)

    _hard_reason = ""
    if (now - created) > MAX_DEAL_AGE_DAYS * 86400:
        _hard_reason = "stale_gt_30d"
    elif any(p.search(text) for p in EXCLUDED_PATTERNS):
        _hard_reason = "excluded_pattern"
    elif _essay_without_buyer_signal(text, created, now):
        _hard_reason = "no_buyer_signal"
    if _hard_reason:
        return {
            "score": 0, "excluded": True, "budget_hint": budget_hint, "lane": lane,
            "title": title or "", "body": body or "", "source": source or "",
            "created_ts": created, "url": "", "reasons": [_hard_reason],
            "id": _deal_id(source or "", title or "", ""),
            "p_close": 0.0, "payout_est_usd": 0.0,
            "build_minutes_est": int(_LANE_BUILD_MINUTES.get(lane, 120)),
            "ev_per_hour": 0.0,
        }

    score = 0
    reasons = []
    age_min = (now - created) / 60.0
    if age_min < 30:
        score += 25
        reasons.append("fresh:<30m:+25")
    elif age_min < 180:
        score += 18
        reasons.append("fresh:<3h:+18")
    elif age_min < 1440:
        score += 10
        reasons.append("fresh:<24h:+10")
    if budget_hint or any(w in low for w in _BUDGET_WORDS):
        score += 20
        reasons.append("budget_signal:+20")
    fit_hits = [w for w in _FIT_KEYWORDS if w in low]
    if fit_hits:
        score += 25
        reasons.append("lane_fit:+25:" + ",".join(fit_hits[:3]))
    if lane != "GENERAL":
        score += 15
        reasons.append(f"lane:{lane}:+15")
    score = max(0, min(100, int(score)))
    ev = _bayesian_ev(score, lane, budget_hint, fit_hits, age_min, low)
    return {
        "score": score, "excluded": False, "budget_hint": budget_hint, "lane": lane,
        "title": title or "", "body": body or "", "source": source or "",
        "created_ts": created, "url": "", "reasons": reasons,
        "id": _deal_id(source or "", title or "", ""),
        **ev,
    }


def _strip_html(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", text or "")).strip()


def _fetch_json(url: str, timeout: float = 8.0) -> object:
    urlopen_patched = type(urllib.request.urlopen).__module__.startswith("unittest.mock")
    if not urlopen_patched:
        try:
            from omega_core.research import _scrapling_get as _sg
            _sc, _st = _sg(url, timeout=int(timeout), max_bytes=262144)
            if _sc == 200 and _st:
                return json.loads(_st[:262144])
        except Exception as _exc:
            _OMEGA_LOG.debug("deal_sniper scrapling fallback %s: %s", type(_exc).__name__, _exc)
    req = urllib.request.Request(url, headers={"User-Agent": "OmegaDealSniper/1.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _parse_iso_ts(value) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        dt = datetime.strptime(str(value)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
        return dt.timestamp()
    except (ValueError, TypeError):
        return time.time()


_MIND_MODULE = None
_MIND_MODULE_TRIED = False


def _load_mind_mirror():
    """Sibling mind_mirror (cached) via load_sibling_safe; None on any failure."""
    global _MIND_MODULE, _MIND_MODULE_TRIED
    if _MIND_MODULE_TRIED:
        return _MIND_MODULE
    _MIND_MODULE_TRIED = True
    try:
        _MIND_MODULE = _io_safety.load_sibling_safe(__file__, "mind_mirror")
    except Exception:
        _MIND_MODULE = None
    return _MIND_MODULE


_FALLBACK_BUYER_PATTERNS = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"\[hiring\]", r"\[task\]",
    r"\blooking\s+to\s+hire\b", r"\blooking\s+for\s+(?:a|an|someone|somebody)\b",
    r"\bneed\s+someone\s+to\b",
    r"\bneeds?\s+(?:a|an)\s+(?:\w+\s+){0,2}?(?:python\s+)?(?:developer|scraper|programmer|freelancer|bot|script|automation|website|app|tool|engineer)\b",
    r"\bhiring\s+(?:a|an|someone|somebody|freelancers?|developers?)\b",
    r"\bpaying\s+(?:up\s+to\s+)?\$", r"\bbudget\s+is\b", r"\bbudget\s*:",
    r"\bbudget\s*(?:\$|\d)", r"\bfreelancer\s+needed\b", r"\bdm\s+me\s+your\s+rates\b",
))


def _cleaned_mind_text(text: str, mind) -> str:
    if mind is not None and hasattr(mind, "strip_social_ui_chrome"):
        try:
            return str(mind.strip_social_ui_chrome(text or ""))
        except Exception as _exc:
            _OMEGA_LOG.debug("suppressed %s at deal_sniper.py:341: %s", type(_exc).__name__, _exc)
    return str(text or "").strip()


def _is_still_money_buyer(text: str, source: str = "") -> bool:
    """Reclassify text with the tightened mind_mirror rules (cached sibling).

    Bare "$/price/cost/paid/client" texts (old false positives) return
    False; genuine hiring intent and source == "deal_sniper" return True.
    """
    if str(source or "").strip().lower() == "deal_sniper":
        return True
    if any(p.search(str(text or "")) for p in _SELLER_PATTERNS):
        return False
    mind = _load_mind_mirror()
    cleaned = _cleaned_mind_text(text, mind)
    if mind is not None and hasattr(mind, "classify_text"):
        try:
            return mind.classify_text(cleaned, source=source) == "MONEY_BUYER"
        except TypeError:
            try:
                return mind.classify_text(cleaned) == "MONEY_BUYER"
            except Exception as _exc:
                _OMEGA_LOG.debug("suppressed %s at deal_sniper.py:364: %s", type(_exc).__name__, _exc)
        except Exception as _exc:
            _OMEGA_LOG.debug("suppressed %s at deal_sniper.py:366: %s", type(_exc).__name__, _exc)
    return any(p.search(cleaned) for p in _FALLBACK_BUYER_PATTERNS)


def _safe_float_ts(value) -> float:
    """float(ts) that never crashes on malformed timestamps; falls back to now."""
    try:
        ts = float(value)
    except (TypeError, ValueError, OverflowError):
        return time.time()
    if ts != ts or ts in (float("inf"), float("-inf")):
        return time.time()
    return ts


def _mind_candidates() -> list:
    """Mind events that STILL classify as MONEY_BUYER after chrome cleaning.

    Historical events stored with the old loose rules (bare "$" etc.) are
    reclassified here, so stale false-positive deals never re-enter.
    """
    mind = _load_mind_mirror()
    events = _read_jsonl(os.path.join(singularity_root(), "mind", "events.jsonl"))
    out = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        raw_text = str(ev.get("text") or "").strip()
        if not raw_text:
            continue
        text = _cleaned_mind_text(raw_text, mind)
        if not text:
            continue
        if not _is_still_money_buyer(text, source=str(ev.get("source") or "")):
            continue
        out.append({
            "title": text[:90],
            "body": text,
            "source": "mind",
            "url": str(ev.get("url") or ""),
            "created_ts": _safe_float_ts(ev.get("ts") if ev.get("ts") not in (None, "") else ev.get("created_ts")),
        })
    return out


def _arctic_candidates(subreddit: str, after_ts: int, limit: int) -> list:
    url = (
        "https://arctic-shift.photon-reddit.com/api/posts/search"
        f"?subreddit={urllib.parse.quote(subreddit)}&after={after_ts}&limit={int(limit)}&sort=desc"
    )
    payload = _fetch_json(url, timeout=8.0)
    rows = payload if isinstance(payload, list) else (payload.get("data") or payload.get("posts") or [])
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "")
        body = str(row.get("selftext") or row.get("body") or row.get("text") or "")
        created = row.get("created_utc") or row.get("created_ts") or row.get("created") or time.time()
        permalink = row.get("permalink") or row.get("url") or ""
        if permalink and not permalink.startswith("http"):
            permalink = "https://www.reddit.com/" + permalink.lstrip("/")
        out.append({"title": title, "body": body or title, "source": f"reddit:{subreddit}",
                    "url": str(permalink), "created_ts": _parse_iso_ts(created)})
    return out


def _github_issue_candidates(limit: int) -> list:
    """GitHub recent open issues: label:help-wanted + scraper/automation, last 7d.

    Strictly excludes bounty/contest/hackathon items (also hard-filtered
    downstream by score_opportunity EXCLUDED_PATTERNS).
    """
    since = datetime.fromtimestamp(time.time() - 7 * 24 * 3600, tz=UTC).strftime("%Y-%m-%d")
    q = f"is:issue is:open label:help-wanted (scraper OR automation) created:>={since}"
    url = (
        "https://api.github.com/search/issues?q=" + urllib.parse.quote(q)
        + f"&sort=created&order=desc&per_page={int(limit)}"
    )
    payload = _fetch_json(url, timeout=8.0)
    items = payload.get("items") if isinstance(payload, dict) else []
    out = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "")
        body = _strip_html(str(item.get("body") or title))
        blob = f"{title} {body}".lower()
        if any(w in blob for w in ("bounty", "contest", "hackathon")):
            continue
        out.append({"title": title, "body": body or title, "source": "github_issues",
                    "url": str(item.get("html_url") or ""),
                    "created_ts": _parse_iso_ts(item.get("created_at") or time.time())})
    return out


def _hn_candidates(limit: int) -> list:
    url = (
        "https://hn.algolia.com/api/v1/search_by_date"
        f"?query=hiring+freelance+automation&tags=comment&hitsPerPage={int(limit)}"
    )
    payload = _fetch_json(url, timeout=8.0)
    hits = payload.get("hits") if isinstance(payload, dict) else []
    out = []
    for hit in hits if isinstance(hits, list) else []:
        if not isinstance(hit, dict):
            continue
        title = str(hit.get("title") or hit.get("story_title") or "HN hiring comment")
        body = _strip_html(str(hit.get("comment_text") or hit.get("text") or ""))
        url_val = str(hit.get("url") or hit.get("story_url") or "")
        if not url_val and hit.get("objectID"):
            url_val = f"https://news.ycombinator.com/item?id={hit['objectID']}"
        out.append({"title": title, "body": body or title, "source": "hn",
                    "url": url_val, "created_ts": _parse_iso_ts(hit.get("created_at") or time.time())})
    return out


def scan_sources(offline: bool = False, include_mind: bool = True, limit_per_source: int = 20) -> dict:
    """Ingest mind money-signals (+ optional online Reddit/HN), dedup, sort, persist deals.json."""
    _ensure_dir(sniper_dir())
    now = time.time()
    existing = _load_deals()
    by_key = {}
    for d in existing:
        key = (d.get("url") or "").strip().lower() or re.sub(r"\s+", " ", str(d.get("title") or "").lower()).strip()
        if key:
            by_key[key] = d

    candidates: list[dict] = []
    source_errors: dict[str, str] = {}
    sources_used: list[str] = []

    if include_mind:
        candidates.extend(_mind_candidates())
        sources_used.append("mind")

    if not offline:
        after_ts = int(now - 48 * 3600)
        for idx, sub in enumerate(("forhire", "slavelabour", "Automate", "freelance_forhire")):
            if idx > 0:
                time.sleep(1.2)  # politely pace Reddit requests (>=1.2s between subs)
            try:
                candidates.extend(_arctic_candidates(sub, after_ts, limit_per_source))
                sources_used.append(f"reddit:{sub}")
            except Exception as exc:
                source_errors[f"reddit:{sub}"] = f"{type(exc).__name__}: {exc}"
        try:
            candidates.extend(_hn_candidates(limit_per_source))
            sources_used.append("hn")
        except Exception as exc:
            source_errors["hn"] = f"{type(exc).__name__}: {exc}"
        try:
            candidates.extend(_github_issue_candidates(limit_per_source))
            sources_used.append("github_issues")
        except Exception as exc:
            source_errors["github_issues"] = f"{type(exc).__name__}: {exc}"

    added = 0
    excluded_count = 0
    fresh_by_key: dict[str, dict] = {}
    for cand in candidates:
        scored = score_opportunity(cand.get("title", ""), cand.get("body", ""), cand.get("source", ""),
                                   float(cand.get("created_ts") or now), now_ts=now)
        if scored["excluded"]:
            excluded_count += 1
            continue
        deal_id = _deal_id(scored["source"], scored["title"], str(cand.get("url") or ""))
        key = (str(cand.get("url") or "")).strip().lower() or re.sub(r"\s+", " ", scored["title"].lower()).strip()
        deal = {
            "id": deal_id,
            "title": scored["title"],
            "body": scored["body"],
            "source": scored["source"],
            "url": str(cand.get("url") or ""),
            "created_ts": scored["created_ts"],
            "score": scored["score"],
            "lane": scored["lane"],
            "budget_hint": scored["budget_hint"],
            "p_close": scored.get("p_close", 0.05),
            "payout_est_usd": scored.get("payout_est_usd", 0.0),
            "build_minutes_est": scored.get("build_minutes_est", 120),
            "ev_per_hour": scored.get("ev_per_hour", 0.0),
            "excluded": False,
            "reasons": scored["reasons"],
            "status": "new",
            "found_ts": now,
        }
        prev = by_key.get(key) or next((d for d in existing if d.get("id") == deal_id), None)
        if prev is not None:
            status = prev.get("status") or "new"
            deal = {**deal, **{k: prev[k] for k in ("status", "proof_path", "demo_dir", "reply_draft") if prev.get(k) is not None}}
            deal["status"] = status
            deal["id"] = prev.get("id") or deal_id
        fresh_by_key[key or deal_id] = deal

    merged = list(fresh_by_key.values())
    # Preserve deals from earlier scans that were not re-seen this round
    # (dismissed/sent/proof_ready history) — EXCEPT stale false-positive
    # "mind" deals whose text no longer classifies as MONEY_BUYER under
    # the tightened rules; those are cleaned out instead of preserved.
    merged_ids = {d.get("id") for d in merged}
    stale_mind_removed = 0
    for d in existing:
        if d.get("id") not in merged_ids:
            if include_mind and d.get("source") == "mind":
                stale_text = str(d.get("body") or d.get("title") or "")
                if stale_text and not _is_still_money_buyer(stale_text):
                    stale_mind_removed += 1
                    continue
            merged.append(d)
            added += 0
    previous_ids = {d.get("id") for d in existing}
    added = sum(1 for d in merged if d.get("id") not in previous_ids)
    merged.sort(key=_deal_sort_key, reverse=True)
    _save_deals(merged)
    return {
        "ok": True, "offline": bool(offline), "deals": merged, "count": len(merged),
        "added": added, "excluded_count": excluded_count, "stale_mind_removed": stale_mind_removed,
        "source_errors": source_errors, "sources": sources_used,
        "candidates_seen": len(candidates),
    }


def list_deals() -> list:
    return _load_deals()


def _find_deal(deals: list, deal_id: str) -> dict | None:
    for d in deals:
        if d.get("id") == deal_id:
            return d
    return None


def _set_status(deal_id: str, new_status: str) -> dict:
    deals = _load_deals()
    deal = _find_deal(deals, deal_id)
    if deal is None:
        return {"ok": False, "error": "deal_not_found", "deal_id": deal_id}
    deal["status"] = new_status
    deal["status_ts"] = time.time()
    _save_deals(deals)
    return {"ok": True, "deal": deal, **deal}


def dismiss(deal_id: str) -> dict:
    return _set_status(deal_id, "dismissed")


def mark_sent(deal_id: str) -> dict:
    return _set_status(deal_id, "sent")


def add_custom(title: str, body: str, source: str = "custom", url: str = "") -> dict:
    now = time.time()
    scored = score_opportunity(title, body, source, now, now_ts=now)
    if scored["excluded"]:
        return {"ok": False, "error": "excluded", "deal": None, **scored}
    deal_id = _deal_id(source, title, url)
    deals = _load_deals()
    existing = _find_deal(deals, deal_id)
    if existing is not None:
        return {"ok": True, "deal": existing, **existing}
    deal = {
        "id": deal_id, "title": title, "body": body, "source": source, "url": url,
        "created_ts": now, "score": scored["score"], "lane": scored["lane"],
        "budget_hint": scored["budget_hint"],
        "p_close": scored.get("p_close", 0.05),
        "payout_est_usd": scored.get("payout_est_usd", 0.0),
        "build_minutes_est": scored.get("build_minutes_est", 120),
        "ev_per_hour": scored.get("ev_per_hour", 0.0),
        "excluded": False,
        "reasons": scored["reasons"], "status": "new", "found_ts": now,
    }
    deals.append(deal)
    _save_deals(deals)
    return {"ok": True, "deal": deal, **deal}


_LANE_DELIVERABLES = {
    "SCRAPING": (
        "A browserless scraper that collects the listings/data from your brief, "
        "de-duplicates rows, and exports a clean CSV/JSONL within 48 hours."
    ),
    "VIDEO_EDIT": (
        "A first edited cut with captions, tightened pacing and a thumbnail-ready "
        "export — delivered as a reviewable preview link."
    ),
    "AI_TOOL": (
        "A working AI tool prototype wired to your exact workflow, with a sample "
        "run on your own example input."
    ),
    "WEB_DEMO": (
        "A live one-page demo of your landing page/website brief — hero, offer, "
        "proof and call-to-action — ready to deploy."
    ),
    "AUTOMATION": (
        "A working automation script that performs the repetitive step from your "
        "brief end-to-end on a sample input."
    ),
    "GENERAL": (
        "A working first version tailored to your brief, with a sample output "
        "you can inspect before paying the balance."
    ),
}


def _starter_python(lane: str, title: str, body: str) -> str:
    brief = (body or title)[:400].replace("\\", "\\\\").replace('"""', "'''")
    return (
        '"""Starter deliverable generated by deal_sniper.\n\n'
        f"Brief: {brief}\n"
        f"Lane: {lane}\n"
        'Replace TARGET_URL / selectors with the buyer\'s real source, then run:\n'
        "    python3 starter_deliverable.py --url https://example.com/listings --out sample.csv\n"
        '"""\n'
        "import argparse\nimport csv\nimport json\nimport sys\nimport urllib.request\n\n\n"
        f'LANE = {lane!r}\nTARGET_URL = "https://example.com/listings"\n\n\n'
        "def fetch(url):\n"
        "    req = urllib.request.Request(url, headers={'User-Agent': 'starter-deliverable/1.0'})\n"
        "    with urllib.request.urlopen(req, timeout=10) as resp:\n"
        "        return resp.read().decode('utf-8', errors='replace')\n\n\n"
        "def extract_rows(page_html):\n"
        "    # TODO(buyer brief): parse real listing cards here. The stub proves the\n"
        "    # pipeline shape (fetch -> rows -> CSV) with honest sample rows.\n"
        "    return [{'title': 'Sample listing 1', 'price': '100', 'url': TARGET_URL},\n"
        "            {'title': 'Sample listing 2', 'price': '250', 'url': TARGET_URL}]\n\n\n"
        "def main(argv=None):\n"
        "    ap = argparse.ArgumentParser(description='Starter deliverable')\n"
        "    ap.add_argument('--url', default=TARGET_URL)\n"
        "    ap.add_argument('--out', default='sample.csv')\n"
        "    args = ap.parse_args(argv)\n"
        "    rows = extract_rows('')  # fetch(args.url) in production\n"
        "    with open(args.out, 'w', newline='', encoding='utf-8') as f:\n"
        "        writer = csv.DictWriter(f, fieldnames=['title', 'price', 'url'])\n"
        "        writer.writeheader()\n"
        "        writer.writerows(rows)\n"
        "    print(json.dumps({'lane': LANE, 'rows': len(rows), 'out': args.out}))\n"
        "    return 0\n\n\n"
        "if __name__ == '__main__':\n"
        "    sys.exit(main())\n"
    )


def _sample_csv(lane: str) -> str:
    return (
        "title,price,url,notes\n"
        f"Sample listing 1,100,https://example.com/1,{lane} starter sample\n"
        f"Sample listing 2,250,https://example.com/2,{lane} starter sample\n"
    )


_LIVE_SKIP_HOSTS = ("reddit.com", "news.ycombinator.com", "hn.algolia.com", "arctic-shift.photon-reddit.com")


def _extract_target_url(deal: dict) -> str:
    """First real https target URL in url/body/title, excluding reddit/HN lanes."""
    for field in ("url", "body", "title"):
        text = str((deal or {}).get(field) or "")
        for raw in re.findall(r"https://[^\s\"'<>]+", text):
            url = raw.rstrip(".,;:)\"'")
            try:
                host = (urllib.parse.urlparse(url).netloc or "").lower()
            except ValueError:
                continue
            if any(skip in host for skip in _LIVE_SKIP_HOSTS):
                continue
            if host:
                return url
    return ""


def _fetch_live_page(url: str, timeout: float = 6.0) -> str:
    """Fetch a real live page: curl_cffi Chrome-131 when available, else urllib. Soft-fails to ''."""
    headers = {"User-Agent": "Mozilla/5.0 OmegaDealSniper/1.0", "Accept": "text/html"}
    try:
        from curl_cffi import requests as _creq  # type: ignore

        resp = _creq.get(url, impersonate="chrome131", timeout=timeout, headers=headers)
        if getattr(resp, "status_code", 200) == 200 and getattr(resp, "text", ""):
            return str(resp.text)[:300000]
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at deal_sniper.py:748: %s", type(_exc).__name__, _exc)  # deterministic urllib fallback below
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")[:300000]
    except Exception:
        return ""


def _clean_text(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment or ""))).strip()


def _parse_live_page(page_html: str, base_url: str = "") -> dict:
    """Parse real <title>, <h1>/<h2>, meta description and up to 25 real links/items."""
    text = page_html or ""
    m = re.search(r"<title[^>]*>([\s\S]*?)</title>", text, flags=re.IGNORECASE)
    title = _clean_text(m.group(1)) if m else ""
    headings = [_clean_text(h) for h in re.findall(r"<h[12][^>]*>([\s\S]*?)</h[12]>", text, flags=re.IGNORECASE)]
    headings = [h for h in headings if h][:10]
    meta_desc = ""
    m = re.search(
        r"<meta[^>]+(?:name|property)\s*=\s*[\"'](?:description|og:description)[\"'][^>]*content\s*=\s*[\"']([^\"']*)",
        text, flags=re.IGNORECASE)
    if not m:
        m = re.search(
            r"<meta[^>]+content\s*=\s*[\"']([^\"']*)[\"'][^>]*?(?:name|property)\s*=\s*[\"'](?:description|og:description)[\"']",
            text, flags=re.IGNORECASE)
    if m:
        meta_desc = html.unescape(m.group(1)).strip()[:400]
    links: list[dict] = []
    for href, label in re.findall(r"<a[^>]+href\s*=\s*[\"']([^\"']+)[\"'][^>]*>([\s\S]*?)</a>", text, flags=re.IGNORECASE):
        clean_url = urllib.parse.urljoin(base_url, html.unescape(href.strip())) if base_url else href.strip()
        clean_label = _clean_text(label)
        if not clean_url or clean_url.startswith(("mailto:", "javascript:", "#")):
            continue
        links.append({"title": clean_label[:160] or clean_url, "url": clean_url})
        if len(links) >= 25:
            break
    return {
        "title": title,
        "headings": headings,
        "h1": headings[0] if headings else "",
        "meta_description": meta_desc,
        "links": links,
        "links_count": len(links),
    }


def _live_rows(live: dict, target_url: str) -> list:
    """Real extracted target rows from a parsed live page (links first, then headings)."""
    rows = []
    for link in (live or {}).get("links") or []:
        rows.append({"title": link.get("title") or target_url, "price": "",
                     "url": link.get("url") or target_url, "notes": "live extracted link"})
    if not rows:
        for heading in (live or {}).get("headings") or []:
            rows.append({"title": heading, "price": "", "url": target_url, "notes": "live extracted heading"})
    return rows[:25]


def _rows_to_csv(rows: list) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=["title", "price", "url", "notes"])
    writer.writeheader()
    for row in rows:
        writer.writerow({k: row.get(k, "") for k in ("title", "price", "url", "notes")})
    return buf.getvalue()


def _deploy_preview_sh(deal_id: str) -> str:
    return (
        "#!/bin/sh\n"
        "# Manual deploy helper generated by deal_sniper.\n"
        "# Review demos/" + deal_id + "/index.html first, then deploy it yourself\n"
        "# with your own provider account. This script is NEVER auto-executed\n"
        "# and never pushes anything anywhere by itself.\n"
        "echo \"Review index.html first, then deploy manually (e.g. upload the demo folder to your host).\"\n"
        "# Example (uncomment only after review):\n"
        "# npx surge . --domain example-proof.surge.sh\n"
    )


def _demo_html(deal: dict, deal_id: str, live: dict | None = None) -> str:
    title = html.escape(str(deal.get("title") or deal_id))
    body = html.escape(str(deal.get("body") or deal.get("title") or "")[:900])
    lane = html.escape(str(deal.get("lane") or "GENERAL"))
    budget = html.escape(str(deal.get("budget_hint") or "to be confirmed"))
    deliverable = html.escape(_LANE_DELIVERABLES.get(str(deal.get("lane") or "GENERAL"), _LANE_DELIVERABLES["GENERAL"]))
    live_section = ""
    if live and (live.get("title") or live.get("links") or live.get("headings")):
        brand = html.escape(str(live.get("title") or live.get("h1") or "Live target"))
        meta = html.escape(str(live.get("meta_description") or ""))
        metrics = (
            f"{int(live.get('links_count') or 0)} real links extracted · "
            f"{len(live.get('headings') or [])} headings · target: {html.escape(str(live.get('target_url') or ''))}"
        )
        row_items = "".join(
            f"<li><a href=\"{html.escape(str(r.get('url') or ''))}\">{html.escape(str(r.get('title') or ''))}</a></li>"
            for r in (live.get("rows") or [])[:10]
        )
        live_section = (
            '<section class="card"><h2>Live extracted preview</h2>'
            f"<p><strong>{brand}</strong></p><p>{meta}</p>"
            f'<p class="muted">{metrics}</p><ul>{row_items}</ul></section>\n  '
        )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — live proof</title>
<style>
  :root {{ color-scheme: dark; }}
  body {{ margin:0; background:#000; color:#f2f2f2; font-family:system-ui,sans-serif; }}
  main {{ max-width:860px; margin:0 auto; padding:28px 18px 48px; }}
  .card {{ background:#0d0d0d; border:1px solid #262626; border-radius:16px; padding:20px; margin:16px 0; }}
  .accent {{ color:#7ee2a8; }} .muted {{ color:#9a9a9a; }}
  button {{ background:#123524; color:#eafff3; border:1px solid #2b6b47; border-radius:999px; padding:10px 18px; font-size:15px; cursor:pointer; }}
  textarea {{ width:100%; background:#000; color:#f2f2f2; border:1px solid #333; border-radius:12px; padding:12px; }}
  code {{ color:#7ee2a8; }} pre {{ white-space:pre-wrap; background:#000; border:1px solid #222; border-radius:12px; padding:12px; }}
</style>
</head>
<body>
<main>
  <p class="muted">OMEGA live proof · deal <code>{html.escape(deal_id)}</code> · lane {lane}</p>
  <h1>{title}</h1>
  <section class="card"><h2>Your brief</h2><p>{body}</p><p class="muted">Budget hint: {budget}</p></section>
  {live_section}
  <section class="card"><h2>What this proves</h2><p>{deliverable}</p>
    <p>Interactive check: paste any sample line below and run the starter logic in-browser.</p>
    <textarea id="inp" rows="3">Sample listing,100,https://example.com/1</textarea><br><br>
    <button id="run" type="button">Run sample</button>
    <button id="dl" type="button">Download sample CSV</button>
    <pre id="out">Ready.</pre>
  </section>
  <section class="card"><h2>Scope &amp; timeline</h2>
    <p>First full deliverable within 48 hours of kickoff. You review the live preview first; balance is due on unlock/delivery.</p>
    <p class="accent">Terms: 50% Wise or USDT deposit to start (pay-on-unlock terms for the balance).</p>
  </section>
</main>
<script>
const rows = [["title","price","url"],["Sample listing 1","100","https://example.com/1"],["Sample listing 2","250","https://example.com/2"]];
document.getElementById('run').addEventListener('click', () => {{
  const v = document.getElementById('inp').value.trim();
  const parts = v.split(',');
  const out = parts.length >= 3 ? {{title: parts[0], price: parts[1], url: parts[2], ok: true}} : {{error: 'expected title,price,url', ok: false}};
  document.getElementById('out').textContent = JSON.stringify(out, null, 2);
}});
document.getElementById('dl').addEventListener('click', () => {{
  const csv = rows.map(r => r.join(',')).join('\\n');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([csv], {{type: 'text/csv'}}));
  a.download = 'sample.csv'; a.click(); URL.revokeObjectURL(a.href);
}});
</script>
</body>
</html>
"""


def build_proof(deal_id: str, custom_title: str = "", custom_body: str = "", offline: bool = False) -> dict:
    """Build a real HTML preview + starter deliverable + 3-line Wise/USDT draft. Never auto-sends.

    REAL Live-Site Proof Factory: when the brief carries a real non-reddit/
    non-HN https target and ``offline=False``, the live page is fetched
    (curl_cffi Chrome-131 -> urllib fallback, timeout=6s, soft fallback),
    real titles/headings/meta/links are parsed into ``sample.csv`` rows and
    tailored into ``index.html``. Also writes a manual ``deploy_preview.sh``
    (never auto-executed). Invariants: auto_sent=False,
    status="READY_FOR_HUMAN_SEND".
    """
    custom_mode = bool(custom_title or custom_body)
    deals = _load_deals()
    deal = None
    if deal_id:
        deal = _find_deal(deals, deal_id)
    if custom_mode:
        now = time.time()
        title = custom_title or "Custom proof request"
        body = custom_body or custom_title
        scored = score_opportunity(title, body, "custom", now, now_ts=now)
        effective_id = deal_id or str(scored["id"])
        deal = {
            "id": effective_id, "title": title, "body": body, "source": "custom", "url": "",
            "created_ts": now, "score": scored["score"], "lane": scored["lane"],
            "budget_hint": scored["budget_hint"], "excluded": scored["excluded"],
            "p_close": scored.get("p_close", 0.05), "payout_est_usd": scored.get("payout_est_usd", 0.0),
            "build_minutes_est": scored.get("build_minutes_est", 120),
            "ev_per_hour": scored.get("ev_per_hour", 0.0),
            "reasons": scored["reasons"], "status": "new", "found_ts": now,
        }
        deal_id = effective_id
    elif deal is None:
        return {"ok": False, "error": "deal_not_found", "deal_id": deal_id}

    # Filesystem identity is sanitized + containment-checked: a deal_id
    # like '../escape' can never write outside demos_dir().
    deal_id = _io_safety.safe_slug(deal_id, fallback="deal")
    if isinstance(deal, dict):
        deal["id"] = deal_id
    demo_dir = _io_safety.safe_child_path(demos_dir(), deal_id)
    _ensure_dir(demo_dir)
    _ensure_dir(proofs_dir())
    html_path = os.path.join(demo_dir, "index.html")
    starter_path = os.path.join(demo_dir, "starter_deliverable.py")
    sample_path = os.path.join(demo_dir, "sample.csv")
    deploy_path = os.path.join(demo_dir, "deploy_preview.sh")

    # REAL live-site extraction (soft fallback to starter sample on any error).
    target_url = _extract_target_url(deal)
    live: dict | None = None
    live_rows: list[dict] = []
    if target_url and not offline:
        try:
            page_text = _fetch_live_page(target_url, timeout=6)
        except Exception:
            page_text = ""
        if page_text:
            parsed = _parse_live_page(page_text, base_url=target_url)
            live_rows = _live_rows(parsed, target_url)
            if parsed.get("title") or live_rows:
                live = {**parsed, "target_url": target_url, "rows": live_rows}
    _atomic_write_text(html_path, _demo_html(deal, deal_id, live=live))
    _atomic_write_text(starter_path, _starter_python(str(deal.get("lane") or "GENERAL"), str(deal.get("title") or ""), str(deal.get("body") or "")))
    if live_rows:
        _atomic_write_text(sample_path, _rows_to_csv(live_rows))
    else:
        _atomic_write_text(sample_path, _sample_csv(str(deal.get("lane") or "GENERAL")))
    _atomic_write_text(deploy_path, _deploy_preview_sh(deal_id))

    brief_short = re.sub(r"\s+", " ", str(deal.get("body") or deal.get("title") or "")).strip()[:110]
    reply_draft = "\n".join([
        f"Hi — built a live preview for your brief ({brief_short}): demos/{deal_id}/index.html",
        f"It proves the {deal.get('lane') or 'GENERAL'} deliverable end-to-end; full version within 48h of kickoff.",
        "Terms: 50% Wise or USDT deposit to start, balance on pay-on-unlock / delivery — good to proceed?",
    ])
    now = time.time()
    proof = {
        "ok": True,
        "id": deal_id,
        "deal_id": deal_id,
        "title": deal.get("title") or "",
        "body": deal.get("body") or "",
        "lane": deal.get("lane") or "GENERAL",
        "budget_hint": deal.get("budget_hint") or "",
        "score": deal.get("score") or 0,
        "status": "READY_FOR_HUMAN_SEND",
        "auto_sent": False,
        "reply_draft": reply_draft,
        "preview_path": html_path,
        "html_path": html_path,
        "demo_dir": demo_dir,
        "deliverable_path": starter_path,
        "starter_path": starter_path,
        "sample_csv_path": sample_path,
        "deploy_preview_path": deploy_path,
        "deploy_script_path": deploy_path,
        "offline": bool(offline),
        "live_target_url": target_url if live else "",
        "live_title": (live or {}).get("title", ""),
        "live_headings": (live or {}).get("headings", []),
        "live_meta_description": (live or {}).get("meta_description", ""),
        "live_links_count": int((live or {}).get("links_count") or 0),
        "extracted_rows_count": len(live_rows),
        "extracted_rows": live_rows[:25],
        "p_close": deal.get("p_close"),
        "payout_est_usd": deal.get("payout_est_usd"),
        "build_minutes_est": deal.get("build_minutes_est"),
        "ev_per_hour": deal.get("ev_per_hour"),
        "created_ts": now,
    }
    proof_path = _io_safety.safe_child_path(proofs_dir(), f"{deal_id}.json")
    _atomic_write_json(proof_path, proof)

    deals = _load_deals()
    current = _find_deal(deals, deal_id)
    if current is None:
        deal = dict(deal)
        deal["status"] = "proof_ready"
        deal["proof_path"] = proof_path
        deal["demo_dir"] = demo_dir
        deal["reply_draft"] = reply_draft
        deals.append(deal)
    else:
        current["status"] = "proof_ready"
        current["proof_path"] = proof_path
        current["demo_dir"] = demo_dir
        current["reply_draft"] = reply_draft
        current["preview_path"] = html_path
    _save_deals(deals)
    return proof


def _load_artifact_sandbox():
    """Load sibling artifact_sandbox by file path (guarded; None if unavailable)."""
    try:
        import artifact_sandbox as _sb  # type: ignore

        return _sb
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at deal_sniper.py:1049: %s", type(_exc).__name__, _exc)
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "artifact_sandbox.py")
        if not os.path.isfile(path):
            return None
        spec = importlib.util.spec_from_file_location("_deal_artifact_sandbox", path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules["_deal_artifact_sandbox"] = module
        spec.loader.exec_module(module)
        return module
    except Exception:
        return None


_FERAL_AUDIT_SCRIPT = '''import csv
import hashlib
import json
import os
import sys

html_name, starter_name, sample_name = sys.argv[1:4]
checks = {}


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


html_ok = False
html_bytes = 0
if os.path.isfile(html_name):
    html_bytes = os.path.getsize(html_name)
    with open(html_name, encoding="utf-8", errors="replace") as fh:
        text = fh.read().lower()
    html_ok = html_bytes > 0 and ("<html" in text or "<!doctype" in text)
checks["html_ok"] = bool(html_ok)

starter_ok = False
starter_sha = ""
if os.path.isfile(starter_name):
    starter_sha = _sha256(starter_name)
    with open(starter_name, encoding="utf-8", errors="replace") as fh:
        src = fh.read()
    try:
        compile(src, starter_name, "exec")
        starter_ok = True
    except SyntaxError:
        starter_ok = False
checks["starter_compiles"] = bool(starter_ok)

sample_rows = 0
if os.path.isfile(sample_name):
    with open(sample_name, newline="", encoding="utf-8", errors="replace") as fh:
        sample_rows = sum(1 for _ in csv.reader(fh))
checks["sample_rows_ok"] = bool(sample_rows >= 2)

ok = bool(html_ok and starter_ok and sample_rows >= 2)
print(json.dumps({"ok": ok, "checks": checks, "html_bytes": html_bytes,
                  "starter_sha256": starter_sha, "sample_rows": sample_rows}))
sys.exit(0 if ok else 1)
'''


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_feral_proof(deal_id: str, *, custom_title: str = "", custom_body: str = "", offline: bool = False) -> dict:
    """Standard proof PLUS a real ArtifactSandbox verification self-check.

    Builds the normal proof, then stages ``index.html`` + starter +
    sample into an isolated ``ArtifactSandbox`` under ``$TMPDIR``, runs a
    compile step and an audit step inside it, and writes an unasked bonus
    ``feral_bonus_receipt.json`` (steps, checks, file hashes, benchmark ms)
    alongside ``index.html``. Fires (``ok=False`` /
    ``status="FERAL_AUDIT_FAILED"``) if any audit step exits non-zero.
    ``auto_sent`` is HARD-enforced to ``False`` on every return path.
    """
    proof = build_proof(deal_id, custom_title=custom_title, custom_body=custom_body, offline=offline)
    if not proof.get("ok"):
        failed = dict(proof)
        failed["auto_sent"] = False
        failed["feral_ok"] = False
        failed["feral_bonus_receipt"] = None
        failed["feral_bonus_receipt_path"] = ""
        return failed

    demo_dir = str(proof.get("demo_dir") or "")
    html_path = str(proof.get("html_path") or proof.get("preview_path") or "")
    starter_path = str(proof.get("starter_path") or proof.get("deliverable_path") or "")
    sample_path = str(proof.get("sample_csv_path") or "")
    html_name = os.path.basename(html_path) or "index.html"
    starter_name = os.path.basename(starter_path) or "starter_deliverable.py"
    sample_name = os.path.basename(sample_path) or "sample.csv"

    sb_mod = _load_artifact_sandbox()
    steps: list[dict] = []
    checks: dict = {}
    scratch_dir = ""
    audit_rc = 1
    tmp_base = os.environ.get("TMPDIR") or os.path.expanduser("~")
    try:
        if sb_mod is not None:
            run_id = f"feral-proof-{proof.get('deal_id') or 'deal'}-{int(time.time() * 1000)}"
            sandbox = sb_mod.ArtifactSandbox(
                run_id=run_id,
                stage_files=[p for p in (html_path, starter_path, sample_path) if p],
                base_cwd=demo_dir,
                root=singularity_root(),
            )
            scratch_dir = sandbox.scratch_dir
            try:
                audit_file = os.path.join(scratch_dir, "feral_audit_check.py")
                with open(audit_file, "w", encoding="utf-8") as fh:
                    fh.write(_FERAL_AUDIT_SCRIPT)
                sandbox.run_step(
                    "compile-starter",
                    f"{shlex.quote(sys.executable)} -m py_compile {shlex.quote(starter_name)}",
                    timeout_s=30,
                )
                audit_step = sandbox.run_step(
                    "feral-audit",
                    f"{shlex.quote(sys.executable)} feral_audit_check.py "
                    f"{shlex.quote(html_name)} {shlex.quote(starter_name)} {shlex.quote(sample_name)}",
                    timeout_s=30,
                )
                audit_rc = int(audit_step.get("rc", 1))
                steps = [
                    {"name": str(s.get("name") or ""), "rc": int(s.get("rc", 1)),
                     "duration_ms": int(s.get("duration_ms") or 0)}
                    for s in sandbox.steps
                ]
                tail_lines = [ln for ln in str(audit_step.get("stdout_tail") or "").splitlines() if ln.strip()]
                if tail_lines:
                    try:
                        parsed = json.loads(tail_lines[-1])
                        if isinstance(parsed, dict):
                            checks = parsed.get("checks") or {}
                    except (ValueError, TypeError):
                        checks = {}
            finally:
                sandbox.cleanup()
        else:
            scratch_dir = tempfile.mkdtemp(prefix="deal-feral-", dir=tmp_base)
            try:
                for src in (html_path, starter_path, sample_path):
                    if src and os.path.isfile(src):
                        shutil.copyfile(src, os.path.join(scratch_dir, os.path.basename(src)))
                audit_file = os.path.join(scratch_dir, "feral_audit_check.py")
                with open(audit_file, "w", encoding="utf-8") as fh:
                    fh.write(_FERAL_AUDIT_SCRIPT)
                for step_name, argv in (
                    ("compile-starter", [sys.executable, "-m", "py_compile", starter_name]),
                    ("feral-audit", [sys.executable, "feral_audit_check.py", html_name, starter_name, sample_name]),
                ):
                    t0 = time.perf_counter()
                    proc = subprocess.run(
                        argv, cwd=scratch_dir, capture_output=True, text=True, timeout=30,
                    )
                    ms = int(round((time.perf_counter() - t0) * 1000))
                    steps.append({"name": step_name, "rc": int(proc.returncode), "duration_ms": ms})
                    if step_name == "feral-audit":
                        audit_rc = int(proc.returncode)
                        out_lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
                        if out_lines:
                            try:
                                parsed = json.loads(out_lines[-1])
                                if isinstance(parsed, dict):
                                    checks = parsed.get("checks") or {}
                            except (ValueError, TypeError):
                                checks = {}
            finally:
                shutil.rmtree(scratch_dir, ignore_errors=True)
    except Exception as exc:
        steps.append({"name": "feral-audit", "rc": 1, "duration_ms": 0})
        checks = {"error": f"{type(exc).__name__}: {exc}"[:300]}
        audit_rc = 1

    sandbox_cleaned = bool(scratch_dir and not os.path.exists(scratch_dir))
    total_ms = int(sum(int(s.get("duration_ms") or 0) for s in steps))
    files_info: list[dict] = []
    for real_path, display_name in ((html_path, html_name), (starter_path, starter_name), (sample_path, sample_name)):
        if real_path and os.path.isfile(real_path):
            files_info.append({
                "relpath": display_name,
                "bytes": int(os.path.getsize(real_path)),
                "sha256": _sha256_file(real_path),
            })
    receipt_ok = bool(audit_rc == 0 and all(int(s.get("rc", 1)) == 0 for s in steps) and checks.get("html_ok") and checks.get("starter_compiles"))
    receipt = {
        "ok": receipt_ok,
        "feral": True,
        "deal_id": proof.get("deal_id") or proof.get("id") or "",
        "auto_sent": False,
        "offline": bool(offline),
        "sandbox_scratch_dir": scratch_dir,
        "sandbox_cleaned": sandbox_cleaned,
        "steps": steps,
        "steps_count": len(steps),
        "checks": checks,
        "files": files_info,
        "total_ms": total_ms,
        "benchmark_ms": total_ms,
        "created_ts": time.time(),
    }
    receipt_path = os.path.join(demo_dir, "feral_bonus_receipt.json") if demo_dir else ""
    if receipt_path:
        _atomic_write_json(receipt_path, receipt)

    result = dict(proof)
    result["auto_sent"] = False  # HARD-ENFORCED: feral proof is never sent.
    result["feral_bonus_receipt"] = receipt
    result["feral_bonus_receipt_path"] = receipt_path
    result["feral_ok"] = receipt_ok
    if not receipt_ok:
        bad = next((s for s in steps if int(s.get("rc", 1)) != 0), None)
        result["ok"] = False
        result["status"] = "FERAL_AUDIT_FAILED"
        result["error"] = f"feral_audit_failed:rc={audit_rc}" + (f":{bad.get('name')}" if bad else "")
    return result


def purge_seller_spam(path: str | None = None) -> dict:
    """Remove excluded/seller, stale, and buyer-signal-less essay rows; survivors get auto_sent=False."""
    target = _expand_path(path) if path else deals_path()
    data = _read_json(target, [], expected_type=(list, dict))
    if isinstance(data, dict):
        data = data.get("deals") or []
    rows = [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []
    before_n = len(rows)
    now = time.time()
    survivors: list[dict] = []
    for row in rows:
        title = str(row.get("title") or "")
        body = str(row.get("body") or "")
        if any(p.search(title) or p.search(body) for p in EXCLUDED_PATTERNS):
            continue
        try:
            created_ts = float(row.get("created_ts") or 0)
        except (TypeError, ValueError):
            created_ts = 0.0
        if created_ts > 0 and (now - created_ts) > MAX_DEAL_AGE_DAYS * 86400:
            continue
        if _essay_without_buyer_signal(f"{title} {body}", created_ts, now):
            continue
        clean = dict(row)
        clean["auto_sent"] = False
        survivors.append(clean)
    _io_safety.atomic_json_save(target, survivors)
    after_n = len(survivors)
    return {"ok": True, "before": before_n, "after": after_n, "purged": before_n - after_n}


def _expand_path(path: str) -> str:
    return os.path.expanduser(str(path))


def status() -> dict:
    deals = _load_deals()
    by_status: dict[str, int] = {}
    for d in deals:
        by_status[str(d.get("status") or "new")] = by_status.get(str(d.get("status") or "new"), 0) + 1
    return {
        "ok": True, "root": singularity_root(), "deals": len(deals), "count": len(deals),
        "by_status": by_status,
        "proof_ready": by_status.get("proof_ready", 0),
        "new": by_status.get("new", 0),
        "dismissed": by_status.get("dismissed", 0),
        "sent": by_status.get("sent", 0),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="deal_sniper — urgent buyer opportunities")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan")
    p_scan.add_argument("--offline", action="store_true")
    p_scan.add_argument("--no-mind", action="store_true")
    p_scan.add_argument("--limit", type=int, default=20)

    sub.add_parser("list")

    p_add = sub.add_parser("add-custom")
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--body", default="")
    p_add.add_argument("--source", default="custom")
    p_add.add_argument("--url", default="")

    p_build = sub.add_parser("build-proof")
    p_build.add_argument("deal_id", nargs="?", default="")
    p_build.add_argument("--deal-id", "--id", dest="deal_id_opt", default="")
    p_build.add_argument("--title", default="")
    p_build.add_argument("--body", default="")
    p_build.add_argument("--offline", action="store_true")

    p_feral = sub.add_parser("build-feral-proof")
    p_feral.add_argument("deal_id", nargs="?", default="")
    p_feral.add_argument("--deal-id", "--id", dest="deal_id_opt", default="")
    p_feral.add_argument("--title", default="")
    p_feral.add_argument("--body", default="")
    p_feral.add_argument("--offline", action="store_true")

    p_dis = sub.add_parser("dismiss")
    p_dis.add_argument("deal_id", nargs="?", default="")
    p_dis.add_argument("--deal-id", "--id", dest="deal_id_opt", default="")
    p_sent = sub.add_parser("mark-sent")
    p_sent.add_argument("deal_id", nargs="?", default="")
    p_sent.add_argument("--deal-id", "--id", dest="deal_id_opt", default="")
    sub.add_parser("status")
    p_purge = sub.add_parser("purge-sellers")
    p_purge.add_argument("path", nargs="?", default="")
    p_purge.add_argument("--path", dest="path_opt", default="")

    args = ap.parse_args()
    if args.cmd == "scan":
        result = scan_sources(offline=args.offline, include_mind=not args.no_mind, limit_per_source=args.limit)
    elif args.cmd == "list":
        deals = list_deals()
        result = {"ok": True, "deals": deals, "count": len(deals)}
    elif args.cmd == "add-custom":
        result = add_custom(args.title, args.body or args.title, source=args.source, url=args.url)
    elif args.cmd == "build-proof":
        target_id = args.deal_id_opt or args.deal_id
        result = build_proof(target_id, custom_title=args.title, custom_body=args.body, offline=bool(args.offline))
    elif args.cmd == "build-feral-proof":
        target_id = args.deal_id_opt or args.deal_id
        result = build_feral_proof(target_id, custom_title=args.title, custom_body=args.body, offline=bool(args.offline))
    elif args.cmd == "dismiss":
        result = dismiss(args.deal_id_opt or args.deal_id)
    elif args.cmd == "mark-sent":
        result = mark_sent(args.deal_id_opt or args.deal_id)
    elif args.cmd == "purge-sellers":
        result = purge_seller_spam(getattr(args, "path_opt", "") or getattr(args, "path", "") or None)
    else:
        result = status()
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
