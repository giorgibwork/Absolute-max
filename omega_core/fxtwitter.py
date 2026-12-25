"""Lightweight Zero-Key X/Twitter JSON Reader via FxEmbed/FxTwitter API v2.

Fetches public X posts, X Articles, threads, profiles (`@handle` or `id:<rest_id>`),
and profile timelines without login, API keys, or a headless browser
(`https://api.fxtwitter.com/2/`). Always uses a custom User-Agent (standard browser
UAs are blocked) and fails gracefully when upstream endpoints return 404/500/503.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any

API_BASE = "https://api.fxtwitter.com/2"
_USER_AGENT = "omega-fxtwitter/1.0"
_STATUS_URL_RX = re.compile(
    r"(?:https?://)?(?:www\.)?(?:x\.com|twitter\.com|fxtwitter\.com|fixupx\.com)/([A-Za-z0-9_]+)/status/(\d+)",
    re.IGNORECASE,
)
_NUMERIC_ID_RX = re.compile(r"^\d{5,25}$")
_HANDLE_RX = re.compile(r"^@?([A-Za-z0-9_]{1,20})$")
_ID_TARGET_RX = re.compile(r"^id:(\d{1,25})$", re.IGNORECASE)


def parse_status_id(target: str) -> str:
    """Extract numeric X status ID from a status URL or bare numeric ID."""
    raw = str(target or "").strip()
    if _NUMERIC_ID_RX.match(raw):
        return raw
    m = _STATUS_URL_RX.search(raw)
    if m:
        return m.group(2)
    return ""


def parse_profile_target(target: str) -> str:
    """Accept '@handle', 'handle', or 'id:<rest_id>' (as documented in FxTwitter v2 OpenAPI)."""
    raw = str(target or "").strip()
    m_id = _ID_TARGET_RX.match(raw)
    if m_id:
        return f"id:{m_id.group(1)}"
    m = _HANDLE_RX.match(raw)
    return m.group(1) if m else ""


def _get_json(path: str, *, timeout_s: float = 12.0) -> dict[str, Any]:
    url = f"{API_BASE}{path}"
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, "Accept": "application/json"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            data = json.loads(raw)
            if not isinstance(data, dict):
                return {"ok": False, "error": "invalid_json_root", "url": url, "elapsed_ms": elapsed_ms}
            return {"ok": True, "url": url, "elapsed_ms": elapsed_ms, "data": data}
    except urllib.error.HTTPError as exc:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {"ok": False, "error": f"http_{exc.code}", "url": url, "elapsed_ms": elapsed_ms}
    except Exception as exc:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:140]}", "url": url, "elapsed_ms": elapsed_ms}


def _compact_status(st: dict[str, Any]) -> dict[str, Any]:
    author = st.get("author") if isinstance(st.get("author"), dict) else {}
    out: dict[str, Any] = {
        "id": str(st.get("id") or ""),
        "url": str(st.get("url") or ""),
        "author": str(author.get("screen_name") or ""),
        "author_id": str(author.get("id") or ""),
        "author_name": str(author.get("name") or ""),
        "created_at": str(st.get("created_at") or ""),
        "text": str(st.get("text") or ""),
        "likes": int(st.get("likes") or 0),
        "reposts": int(st.get("reposts") or st.get("retweets") or 0),
        "replies": int(st.get("replies") or 0),
        "views": int(st.get("views") or 0),
        "lang": str(st.get("lang") or ""),
    }
    article = st.get("article")
    if isinstance(article, dict) and (article.get("title") or article.get("preview_text") or article.get("content")):
        out["article"] = {
            "title": str(article.get("title") or ""),
            "preview_text": str(article.get("preview_text") or "")[:1200],
        }
    return out


def fetch_status(url_or_id: str, *, timeout_s: float = 12.0) -> dict[str, Any]:
    """Fetch a single public X post (or X Article) as clean JSON."""
    sid = parse_status_id(url_or_id)
    if not sid:
        return {"ok": False, "error": "invalid_status_url_or_id"}
    res = _get_json(f"/status/{sid}", timeout_s=timeout_s)
    if not res["ok"]:
        return res
    st = res["data"].get("status")
    if not isinstance(st, dict):
        return {"ok": False, "error": "status_not_found", "url": res["url"], "elapsed_ms": res["elapsed_ms"]}
    return {
        "ok": True,
        "source": "fxtwitter_v2",
        "url": res["url"],
        "elapsed_ms": res["elapsed_ms"],
        "status": _compact_status(st),
    }


def fetch_thread(url_or_id: str, *, timeout_s: float = 15.0) -> dict[str, Any]:
    """Fetch a public X thread containing the given status ID or URL."""
    sid = parse_status_id(url_or_id)
    if not sid:
        return {"ok": False, "error": "invalid_status_url_or_id"}
    res = _get_json(f"/thread/{sid}", timeout_s=timeout_s)
    if not res["ok"]:
        return res
    data = res["data"]
    raw_items: list[dict[str, Any]] = []
    if isinstance(data.get("thread"), list):
        raw_items = [x for x in data["thread"] if isinstance(x, dict)]
    elif isinstance(data.get("status"), dict):
        raw_items = [data["status"]]
    elif isinstance(data.get("results"), list):
        raw_items = [x for x in data["results"] if isinstance(x, dict)]
    items = [_compact_status(x) for x in raw_items]
    return {
        "ok": True,
        "source": "fxtwitter_v2",
        "url": res["url"],
        "elapsed_ms": res["elapsed_ms"],
        "count": len(items),
        "thread": items,
    }


def fetch_profile(handle_or_id: str, *, timeout_s: float = 12.0) -> dict[str, Any]:
    """Fetch an X user profile by '@handle' or 'id:<rest_id>'."""
    target = parse_profile_target(handle_or_id)
    if not target:
        return {"ok": False, "error": "invalid_handle_or_id"}
    res = _get_json(f"/profile/{target}", timeout_s=timeout_s)
    if not res["ok"]:
        return res
    user = res["data"].get("user")
    if not isinstance(user, dict):
        return {"ok": False, "error": "user_not_found", "url": res["url"], "elapsed_ms": res["elapsed_ms"]}
    return {
        "ok": True,
        "source": "fxtwitter_v2",
        "url": res["url"],
        "elapsed_ms": res["elapsed_ms"],
        "user": {
            "id": str(user.get("id") or ""),
            "screen_name": str(user.get("screen_name") or ""),
            "name": str(user.get("name") or ""),
            "description": str(user.get("description") or "")[:400],
            "followers": int(user.get("followers") or 0),
            "following": int(user.get("following") or 0),
            "statuses": int(user.get("statuses") or 0),
            "url": str(user.get("url") or ""),
        },
    }


def fetch_profile_statuses(handle_or_id: str, *, limit: int = 10, timeout_s: float = 15.0) -> dict[str, Any]:
    """Fetch recent public posts from an X profile ('@handle' or 'id:<rest_id>')."""
    target = parse_profile_target(handle_or_id)
    if not target:
        return {"ok": False, "error": "invalid_handle_or_id"}
    res = _get_json(f"/profile/{target}/statuses", timeout_s=timeout_s)
    if not res["ok"]:
        return res
    raw_items = res["data"].get("results") or []
    items = [_compact_status(x) for x in raw_items if isinstance(x, dict)][: max(1, int(limit))]
    return {
        "ok": True,
        "source": "fxtwitter_v2",
        "target": target,
        "url": res["url"],
        "elapsed_ms": res["elapsed_ms"],
        "count": len(items),
        "statuses": items,
    }
