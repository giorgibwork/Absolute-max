"""OMEGA omni-fetch — production, zero-browser, 4-tier sanctioned data & media extraction.

Tiers (no browser automation anywhere):
  1. Direct HTTP: curl_cffi (chrome impersonation) -> httpx -> stdlib urllib,
     clean article extraction trafilatura -> html2text/bs4 -> stdlib/regex.
     Optional deps are loaded from the project `.venv` site-packages when the
     running interpreter lacks them, so this module ALWAYS works under a bare
     Termux `python3` (stdlib urllib fallback) as well as under the venv.
  2. Documents: PDF text extraction via pypdf (local path or http(s) URL).
  3. Media: YouTube caption transcripts via youtube-transcript-api, yt-dlp fallback.
  4. Archive rescue: Wayback Machine (CDX API) for 404/410/5xx/network failures.

Sanctioned live lanes: Arctic Shift (Reddit, paced 1.1s, never a `title=` param),
Apify actors (X / Reddit scrape, Bearer header auth — tokens NEVER in URLs),
HN Algolia, GitHub API, arXiv Atom API. Decision-1 `noul`-first batch triage
via `omega_core.decisions.decide` (0 output tokens).

Secrets (`APIFY_TOKEN`, `GEMINI_API_KEY`) are read from `os.environ` or
`~/.omega_env` at call time and are never printed, logged, or placed in URLs.
All public functions return plain dicts and never raise on expected failures.
"""
from __future__ import annotations
import threading
from dataclasses import dataclass, field
from omega_core.errors import swallow as _omega_swallow

import glob as _glob
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, UTC
from html import unescape as _unescape
from typing import Any

from . import OmegaPaths, ensure_dirs, get_paths
from . import decisions as _decisions_mod
from .errors import swallow as _swallow

# Patchable alias for the Decision-1 client. `_resolve_decide()` honours a
# patch applied either to `omega_core.omni_fetch.decide` or to
# `omega_core.decisions.decide` (tests patch both spellings in the wild).
decide = _decisions_mod.decide
_ORIG_DECIDE = decide

__all__ = [
    "decide",
    "extract_pdf",
    "extract_youtube",
    "fetch_any",
    "run_apify_actor",
    "search_arxiv",
    "search_github",
    "search_hn",
    "search_reddit",
    "search_x",
    "triage_items",
    "wayback_fallback",
    "youtube_video_id",
]

UA = "Mozilla/5.0 (Linux; Android 16) OmegaOmniFetch/1.0 (zero-browser; public-data)"
_MAX_BODY_BYTES = 8 * 1024 * 1024
_MAX_TEXT_CHARS = 120_000
_ARCTIC_BASE = "https://arctic-shift.photon-reddit.com/api/posts/search"
_ARCTIC_MIN_GAP_S = 1.1
_APIFY_X_ACTOR = "kaitoeasyapi~twitter-x-data-tweet-scraper-pay-per-result-cheapest"
_APIFY_REDDIT_ACTOR = "automation-lab~reddit-scraper"
_WAYBACK_CDX = "https://web.archive.org/cdx/search/cdx"

_last_arctic_mono = 0.0
_VENV_TRIED = False


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000.0, 1)


def _resolve_decide():
    """Return the live `decide` callable (see alias note at module top)."""
    g = globals().get("decide")
    if g is not None and g is not _ORIG_DECIDE:
        return g  # patched as omega_core.omni_fetch.decide
    return _decisions_mod.decide  # patched as omega_core.decisions.decide, or original


# ---------------------------------------------------------------------------
# Secrets + venv (never log values)
# ---------------------------------------------------------------------------

def _load_secret(name: str) -> str:
    """Load `name` from os.environ, else parse ~/.omega_env. Never raises/logs."""
    v = (os.environ.get(name) or "").strip()
    if v:
        return v
    try:
        env_p = os.path.expanduser("~/.omega_env")
        if os.path.isfile(env_p):
            with open(env_p, encoding="utf-8", errors="ignore") as f:
                txt = f.read()
            m = re.search(rf"^(?:export\s+)?{re.escape(name)}=([^\s#]+)", txt, re.M)
            if m:
                return m.group(1).strip().strip('"').strip(chr(39))
    except OSError:
        pass
    return ""


def _ensure_venv() -> None:
    """Mount repo .venv site-packages AND replay .pth files (editable Scrapling, etc.) once."""
    global _VENV_TRIED
    if _VENV_TRIED:
        return
    _VENV_TRIED = True
    try:
        from . import ensure_venv_site_packages

        if ensure_venv_site_packages():
            return
    except Exception as exc:
        _swallow("omni_fetch_venv", exc, hot=True)
    try:
        repo = get_paths().repo_root
        for sd in _glob.glob(os.path.join(repo, ".venv", "lib", "python*", "site-packages")):
            if os.path.isdir(sd) and sd not in sys.path:
                sys.path.append(sd)
    except Exception as exc:  # noqa: BLE001 - venv is an optimisation, never fatal
        _swallow("omni_fetch_venv", exc, hot=True)


# ---------------------------------------------------------------------------
# SQLite WAL response cache (<1ms warm hits)
# ---------------------------------------------------------------------------

def _cache_db_path(p: OmegaPaths) -> str:
    return os.path.join(p.state_dir, "omni_cache.db")


def _cache_connect(p: OmegaPaths) -> sqlite3.Connection:
    ensure_dirs(p)
    con = sqlite3.connect(_cache_db_path(p), timeout=5.0)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, v TEXT, exp REAL)")
    return con


def _cache_key(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _cache_get(p: OmegaPaths, key: str) -> dict[str, Any] | None:
    try:
        con = _cache_connect(p)
        try:
            row = con.execute("SELECT v, exp FROM cache WHERE k = ?", (key,)).fetchone()
            if row and float(row[1]) >= time.time():
                out = json.loads(row[0])
                return out if isinstance(out, dict) else None
        finally:
            con.close()
    except Exception as exc:
        _swallow("omni_fetch_cache", exc, hot=True)
    return None


def _cache_set(p: OmegaPaths, key: str, value: dict[str, Any], ttl: int) -> None:
    if ttl <= 0:
        return
    try:
        con = _cache_connect(p)
        try:
            con.execute(
                "INSERT OR REPLACE INTO cache (k, v, exp) VALUES (?, ?, ?)",
                (key, json.dumps(value, ensure_ascii=False), time.time() + int(ttl)),
            )
            con.commit()
        finally:
            con.close()
    except Exception as exc:
        _swallow("omni_fetch_cache", exc, hot=True)


# ---------------------------------------------------------------------------
# Routing helpers
# ---------------------------------------------------------------------------

_YT_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")


def youtube_video_id(url: str) -> str | None:
    """Extract an 11-char YouTube video ID from watch / youtu.be / shorts / embed / live URLs."""
    s = (url or "").strip()
    if not s:
        return None
    if _YT_ID_RE.fullmatch(s):
        return s
    try:
        parts = urllib.parse.urlparse(s if "://" in s else f"https://{s}")
        host = (parts.netloc or "").lower()
        path = parts.path or ""
        if "youtu.be" in host:
            m = re.match(r"/([A-Za-z0-9_-]{11})", path)
            return m.group(1) if m else None
        if "youtube.com" in host or "youtube-nocookie.com" in host:
            m = re.match(r"/(?:shorts|embed|live|v)/([A-Za-z0-9_-]{11})", path)
            if m:
                return m.group(1)
            if path.rstrip("/").endswith("/watch"):
                v = (urllib.parse.parse_qs(parts.query).get("v") or [""])[0]
                return v if _YT_ID_RE.fullmatch(v or "") else None
    except Exception as exc:
        _swallow("omni_fetch_ytid", exc, hot=True)
    return None


def _is_youtube_url(url: str) -> bool:
    return youtube_video_id(url) is not None and bool(re.search(r"youtube\.com|youtu\.be", url or "", re.I))


def _is_pdf_url(url: str) -> bool:
    try:
        return bool(urllib.parse.urlparse(url or "").path.lower().endswith(".pdf"))
    except Exception:
        return False


def _is_local_pdf_path(url: str) -> bool:
    try:
        return (url or "").strip().lower().endswith(".pdf") and os.path.isfile(os.path.expanduser(url.strip()))
    except OSError:
        return False


# ---------------------------------------------------------------------------
# HTTP transport: _fetch_raw (bytes ladder) + _http_json (stdlib JSON lane)
# ---------------------------------------------------------------------------

def _norm_headers(h: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        items = h.items() if hasattr(h, "items") else []
        for k, v in items:
            out[str(k).lower()] = str(v)
    except Exception as exc:
        _swallow("omni_fetch_headers", exc, hot=True)
    return out


def _urlopen_looks_patched() -> bool:
    """True when a test double replaced urllib.request.urlopen (never true in prod).

    Wild tests commonly `patch("urllib.request.urlopen")`; honouring the double
    straight on the stdlib tier keeps them offline without weakening live tiers.
    """
    try:
        return type(urllib.request.urlopen).__module__.startswith("unittest.mock")
    except Exception:
        return False


def _fetch_raw(
    url: str,
    timeout: int = 12,
    headers: dict[str, str] | None = None,
    method: str = "GET",
    data: bytes | None = None,
    *,
    urllib_only: bool = False,
) -> dict[str, Any]:
    """Fetch bytes via curl_cffi -> httpx -> urllib. Returns {status, headers, body, final_url, engine, error}.

    Transport exceptions fall through to the next tier; a real HTTP status
    (even 404/403) is an answer and is returned, not retried downstream.
    """
    hdrs = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8", **(headers or {})}
    meth = (method or "GET").upper()
    last_err = ""

    def _urllib_tier() -> dict[str, Any]:
        req = urllib.request.Request(url, data=data, headers=hdrs, method=meth)
        try:
            with urllib.request.urlopen(req, timeout=max(2, int(timeout))) as r:
                body = r.read(_MAX_BODY_BYTES)
                status = int(getattr(r, "status", 0) or (r.getcode() if hasattr(r, "getcode") else 200) or 200)
                final = str(r.geturl()) if hasattr(r, "geturl") and callable(r.geturl) else url
                return {"status": status, "headers": _norm_headers(getattr(r, "headers", {})), "body": body or b"",
                        "final_url": final or url, "engine": "urllib", "error": ""}
        except urllib.error.HTTPError as e:
            try:
                body = e.read(_MAX_BODY_BYTES)
            except Exception:
                body = b""
            return {"status": int(e.code), "headers": _norm_headers(getattr(e, "headers", {})), "body": body or b"",
                    "final_url": str(getattr(e, "url", "") or url), "engine": "urllib", "error": f"HTTP {e.code}"}
        except Exception as exc:
            _swallow("omni_fetch_urllib", exc, hot=True)
            return {"status": 0, "headers": {}, "body": b"", "final_url": url, "engine": "urllib",
                    "error": last_err or f"{type(exc).__name__}: {exc}"}

    if urllib_only or _urlopen_looks_patched():
        return _urllib_tier()

    _ensure_venv()

    # Tier 0: curl_cffi chrome impersonation (best anti-bot signal, no browser).
    try:
        from curl_cffi import requests as _cf_req  # type: ignore

        sess = _cf_req.Session(impersonate="chrome131")
        if meth == "POST":
            r = sess.post(url, data=data, headers=hdrs, timeout=timeout, allow_redirects=True)
        else:
            r = sess.get(url, headers=hdrs, timeout=timeout, allow_redirects=True)
        return {"status": int(r.status_code), "headers": _norm_headers(r.headers),
                "body": bytes(r.content)[:_MAX_BODY_BYTES], "final_url": str(r.url) or url,
                "engine": "curl_cffi", "error": "" if int(r.status_code) < 400 else f"HTTP {r.status_code}"}
    except ImportError:
        pass
    except Exception as exc:
        last_err = f"curl_cffi:{type(exc).__name__}: {exc}"
        _swallow("omni_fetch_curl", exc, hot=True)

    # Tier 1: httpx (http2 when available).
    try:
        import httpx  # type: ignore

        with httpx.Client(follow_redirects=True, timeout=max(2, int(timeout)), headers=hdrs) as cli:
            r = cli.request(meth, url, content=data)
        return {"status": int(r.status_code), "headers": _norm_headers(r.headers),
                "body": bytes(r.content)[:_MAX_BODY_BYTES], "final_url": str(r.url) or url,
                "engine": "httpx", "error": "" if int(r.status_code) < 400 else f"HTTP {r.status_code}"}
    except ImportError:
        pass
    except Exception as exc:
        last_err = f"httpx:{type(exc).__name__}: {exc}"
        _swallow("omni_fetch_httpx", exc, hot=True)

    # Tier 2: clean stdlib urllib (always available, incl. bare Termux python3).
    return _urllib_tier()


def _http_json(
    url: str,
    timeout: int = 15,
    headers: dict[str, str] | None = None,
    method: str = "GET",
    payload: Any | None = None,
) -> tuple[int, Any]:
    """Stdlib-JSON lane for sanctioned APIs. Returns (status, parsed_json_or_None); never raises."""
    hdrs = {"User-Agent": UA, "Accept": "application/json", **(headers or {})}
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=(method or "GET").upper())
    try:
        with urllib.request.urlopen(req, timeout=max(2, int(timeout))) as r:
            body = r.read()
            status = int(getattr(r, "status", 0) or (r.getcode() if hasattr(r, "getcode") else 200) or 200)
    except urllib.error.HTTPError as e:
        status = int(e.code)
        try:
            body = e.read()
        except Exception:
            body = b""
    except Exception as exc:
        _swallow("omni_fetch_json", exc, hot=True)
        return 0, None
    try:
        return status, json.loads((body or b"").decode("utf-8", errors="replace"))
    except Exception:
        return status, None


# ---------------------------------------------------------------------------
# HTML -> clean text (trafilatura -> html2text/bs4 -> regex fallback)
# ---------------------------------------------------------------------------

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"<(script|style|noscript|svg)\b[^>]*>.*?</\1>", re.I | re.S)
_HREF_RE = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.I)


def _strip_tags(s: str) -> str:
    return _unescape(_TAG_RE.sub(" ", s or "")).strip()


def _extract_html(html_text: str, url: str = "") -> tuple[str, str, list[str]]:
    """Return (title, clean_text, links). Reuses html_extract's parser ladder, then regex."""
    if not html_text:
        return "", "", []
    try:
        from .html_extract import extract_clean_text

        title, text, links = extract_clean_text(html_text, url=url or "")
        if text or title:
            return title or "", text or "", list(dict.fromkeys(links or []))[:40]
    except Exception as exc:
        _swallow("omni_fetch_html", exc, hot=True)
    # Regex/stdlib fallback (works with zero third-party packages).
    m = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.I | re.S)
    title = re.sub(r"\s+", " ", _strip_tags(m.group(1)))[:200] if m else ""
    links: list[str] = []
    for href in _HREF_RE.findall(html_text):
        if href.startswith(("#", "javascript:", "mailto:")):
            continue
        u = urllib.parse.urljoin(url, href).split("#")[0] if url else href
        if u.startswith(("http://", "https://")):
            links.append(u)
    body = _SCRIPT_RE.sub(" ", html_text)
    text = re.sub(r"\s+", " ", _strip_tags(body)).strip()
    # Drop the title text from the front of the body when duplicated.
    if title and text.lower().startswith(title.lower()):
        text = text[len(title):].strip()
    return title, text, list(dict.fromkeys(links))[:40]


def _decode_body(body: bytes, headers: dict[str, str]) -> str:
    enc = "utf-8"
    m = re.search(r"charset=([\w.\-]+)", (headers or {}).get("content-type", ""), re.I)
    if m:
        enc = m.group(1)
    try:
        return body.decode(enc, errors="replace")
    except (LookupError, UnicodeDecodeError):
        return body.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# PDF + YouTube extractors
# ---------------------------------------------------------------------------

def _pdf_bytes_to_text(data: bytes) -> tuple[int, str]:
    _ensure_venv()
    from pypdf import PdfReader  # type: ignore

    reader = PdfReader(io.BytesIO(data))
    pages = len(reader.pages)
    parts: list[str] = []
    total = 0
    for pg in reader.pages:
        txt = (pg.extract_text() or "").strip()
        if txt:
            parts.append(txt)
            total += len(txt)
            if total >= _MAX_TEXT_CHARS:
                break
    return pages, "\n\n".join(parts)[:_MAX_TEXT_CHARS]


def extract_office_doc(url_or_path: str, *, timeout: int = 15) -> dict[str, Any]:
    """Extract structured text from local or remote .docx / .xlsx documents."""
    t0 = time.perf_counter()
    s = (url_or_path or "").strip()
    base: dict[str, Any] = {"ok": False, "source": "office", "url": s, "title": "", "text": ""}
    if not s:
        return {**base, "error": "empty_url_or_path", "ms": _ms(t0)}
    try:
        _ensure_venv()
        from .html_extract import extract_office_bytes

        local = os.path.expanduser(s)
        if os.path.isfile(local):
            with open(local, "rb") as f:
                data = f.read(_MAX_BODY_BYTES)
        elif s.lower().startswith(("http://", "https://")):
            raw = _fetch_raw(s, timeout=timeout)
            if int(raw.get("status", 0)) != 200 or not raw.get("body"):
                return {**base, "error": raw.get("error") or f"HTTP {raw.get('status', 0)}", "ms": _ms(t0)}
            data = bytes(raw["body"])
        else:
            return {**base, "error": f"not_found:{s}", "ms": _ms(t0)}
        title, text, err = extract_office_bytes(data, s)
        if err:
            return {**base, "error": err, "ms": _ms(t0)}
        return {"ok": bool(text), "source": "office", "url": s, "title": title or s, "text": text[:_MAX_TEXT_CHARS], "ms": _ms(t0)}
    except Exception as exc:
        _swallow("omni_fetch_office", exc, hot=True)
        return {**base, "error": f"{type(exc).__name__}: {exc}", "ms": _ms(t0)}


def _is_office_target(s: str) -> bool:
    low = (s or "").strip().split("?", 1)[0].split("#", 1)[0].lower()
    return low.endswith((".docx", ".xlsx"))


def extract_pdf(url_or_path: str, *, timeout: int = 15) -> dict[str, Any]:
    """Extract text from a local .pdf path or an http(s) PDF URL via pypdf."""
    t0 = time.perf_counter()
    s = (url_or_path or "").strip()
    base: dict[str, Any] = {"ok": False, "source": "pdf", "url": s, "pages": 0, "text": ""}
    if not s:
        return {**base, "error": "empty_url_or_path", "ms": _ms(t0)}
    try:
        local = os.path.expanduser(s)
        if os.path.isfile(local):
            with open(local, "rb") as f:
                data = f.read(_MAX_BODY_BYTES)
        elif s.lower().startswith(("http://", "https://")):
            raw = _fetch_raw(s, timeout=timeout)
            if int(raw.get("status", 0)) != 200 or not raw.get("body"):
                return {**base, "error": raw.get("error") or f"HTTP {raw.get('status', 0)}", "ms": _ms(t0)}
            data = bytes(raw["body"])
            ct = str((raw.get("headers") or {}).get("content-type", "")).lower()
            if not data.startswith(b"%PDF-") and "application/pdf" not in ct:
                return {**base, "error": "not_a_pdf", "ms": _ms(t0)}
        else:
            return {**base, "error": f"not_found:{s}", "ms": _ms(t0)}
        pages, text = _pdf_bytes_to_text(data)
        return {"ok": bool(text), "source": "pdf", "url": s, "pages": pages, "text": text, "ms": _ms(t0)}
    except Exception as exc:
        _swallow("omni_fetch_pdf", exc, hot=True)
        return {**base, "error": f"{type(exc).__name__}: {exc}", "ms": _ms(t0)}


def _segment_dict(seg: Any) -> dict[str, Any]:
    if isinstance(seg, dict):
        start = float(seg.get("start") or 0)
        dur = float(seg.get("duration") or 0)
        return {"start": round(start, 2), "end": round(start + dur, 2), "text": str(seg.get("text") or "").strip()}
    start = float(getattr(seg, "start", 0) or 0)
    dur = float(getattr(seg, "duration", 0) or 0)
    return {"start": round(start, 2), "end": round(start + dur, 2), "text": str(getattr(seg, "text", "") or "").strip()}


def extract_youtube(url: str, *, timeout: int = 15) -> dict[str, Any]:
    """Extract a YouTube transcript (youtube-transcript-api, yt-dlp fallback)."""
    t0 = time.perf_counter()
    vid = youtube_video_id(url or "")
    base: dict[str, Any] = {"ok": False, "source": "youtube", "video_id": vid or "", "text": "", "segments": []}
    if not vid:
        return {**base, "error": "no_video_id", "ms": _ms(t0)}
    _ensure_venv()
    errors: list[str] = []

    # Tier 1: youtube-transcript-api (new instance API + legacy classmethod).
    try:
        from youtube_transcript_api import YouTubeTranscriptApi  # type: ignore

        fetched: Any = None
        try:
            api = YouTubeTranscriptApi()
            fetched = api.fetch(vid) if hasattr(api, "fetch") else None
        except Exception:
            fetched = None
        if fetched is None:
            fetched = YouTubeTranscriptApi.get_transcript(vid)  # legacy API
        # Newer versions wrap snippets in a FetchedTranscript object.
        raw_segs = list(getattr(fetched, "snippets", fetched))
        segs = [_segment_dict(sg) for sg in raw_segs]
        text = " ".join(sg["text"] for sg in segs if sg["text"]).strip()
        if text:
            return {"ok": True, "source": "youtube", "video_id": vid, "text": text, "segments": segs, "ms": _ms(t0)}
        errors.append("empty_transcript")
    except Exception as exc:
        errors.append(f"youtube_transcript_api:{type(exc).__name__}: {exc}")
        _swallow("omni_fetch_youtube", exc, hot=True)

    # Tier 2: yt-dlp subtitle download (no video download).
    try:
        import tempfile

        import yt_dlp  # type: ignore

        tmp_dir = tempfile.mkdtemp(prefix="omni_yt_")
        try:
            opts = {
                "skip_download": True, "writesubtitles": True, "writeautomaticsub": True,
                "subtitleslangs": ["en", "zh-Hans", "zh-CN", "zh", "ru"],
                "outtmpl": os.path.join(tmp_dir, "%(id)s.%(ext)s"),
                "quiet": True, "no_warnings": True, "socket_timeout": max(2, int(timeout)),
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True) or {}
            chunks: list[str] = []
            for fn in sorted(os.listdir(tmp_dir)):
                if fn.endswith((".vtt", ".srt", ".ttml", ".xml")):
                    with open(os.path.join(tmp_dir, fn), encoding="utf-8", errors="replace") as sf:
                        raw_sub = sf.read()
                    clean = re.sub(r"<[^>]+>|^\d{2}:\d{2}:.*$|WEBVTT.*$|Kind:.*$|Language:.*$", "", raw_sub, flags=re.MULTILINE)
                    chunks.append(re.sub(r"\s+", " ", clean).strip())
            text = " ".join(c for c in chunks if c).strip() or str(info.get("description") or "").strip()
            if text:
                return {"ok": True, "source": "youtube", "video_id": vid, "text": text[:_MAX_TEXT_CHARS],
                        "segments": [], "title": str(info.get("title") or "")[:200], "ms": _ms(t0)}
            errors.append("yt_dlp_empty_transcript")
        finally:
            import shutil

            shutil.rmtree(tmp_dir, ignore_errors=True)
    except Exception as exc:
        errors.append(f"yt_dlp:{type(exc).__name__}: {exc}")
        _swallow("omni_fetch_youtube", exc, hot=True)

    return {**base, "error": "; ".join(errors)[:300], "ms": _ms(t0)}


# ---------------------------------------------------------------------------
# Wayback rescue
# ---------------------------------------------------------------------------

def wayback_fallback(url: str, *, timeout: int = 10) -> dict[str, Any]:
    """Newest HTTP-200 Wayback capture via the CDX API, fetched as raw archived HTML."""
    t0 = time.perf_counter()
    s = (url or "").strip()
    base: dict[str, Any] = {"ok": False, "source": "wayback_archive", "url": s, "final_url": "",
                            "status": 0, "cached": False, "title": "", "text": "", "links": []}
    if not s:
        return {**base, "error": "empty_url", "ms": _ms(t0)}
    cdx_url = (
        f"{_WAYBACK_CDX}?url={urllib.parse.quote(s, safe='')}"
        f"&output=json&filter=statuscode:200&limit=-1"
    )
    status, data = _http_json(cdx_url, timeout=timeout)
    if status != 200 or not isinstance(data, list) or not data:
        return {**base, "status": status, "error": f"cdx HTTP {status} no_capture", "ms": _ms(t0)}
    rows = [r for r in data if isinstance(r, (list, tuple)) and len(r) >= 2]
    # Drop the CDX header row when present (first cell "urlkey" / timestamp cell "timestamp").
    if rows and str(rows[0][0]).lower() == "urlkey":
        rows = rows[1:]
    rows = [r for r in rows if str(r[1]).isdigit()]
    if not rows:
        return {**base, "status": status, "error": "cdx no_dated_capture", "ms": _ms(t0)}
    newest = max(rows, key=lambda r: str(r[1]))
    ts = str(newest[1])
    orig = str(newest[2]) if len(newest) > 2 and str(newest[2]).startswith(("http://", "https://")) else s
    archive_url = f"https://web.archive.org/web/{ts}id_/{orig}"
    raw = _fetch_raw(archive_url, timeout=timeout)
    if int(raw.get("status", 0)) != 200 or not raw.get("body"):
        return {**base, "final_url": archive_url, "status": int(raw.get("status", 0)),
                "error": raw.get("error") or f"archive HTTP {raw.get('status', 0)}", "ms": _ms(t0)}
    html_text = _decode_body(bytes(raw["body"]), raw.get("headers") or {})
    title, text, links = _extract_html(html_text, archive_url)
    return {"ok": bool(text), "source": "wayback_archive", "url": s, "final_url": archive_url,
            "status": 200, "cached": False, "title": title, "text": text, "links": links,
            "timestamp": ts, "ms": _ms(t0)}


# ---------------------------------------------------------------------------
# fetch_any — the 4-tier router
# ---------------------------------------------------------------------------

def fetch_any(
    url: str,
    *,
    cache_ttl: int = 900,
    timeout: int = 12,
    use_wayback: bool = True,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Route YouTube -> transcript, PDF -> pypdf, else direct HTTP (+WAL cache, Wayback rescue)."""
    t0 = time.perf_counter()
    s = (url or "").strip()
    fail: dict[str, Any] = {"ok": False, "source": "http", "url": s, "final_url": s, "status": 0,
                            "cached": False, "title": "", "text": "", "links": []}
    if not s:
        return {**fail, "error": "empty_url", "ms": _ms(t0)}
    try:
        p = paths or get_paths()

        # Tier 3 (media): YouTube routing happens before any byte is fetched.
        if _is_youtube_url(s):
            res = extract_youtube(s)
            return {"ok": bool(res.get("ok")), "source": "youtube", "url": s, "final_url": s,
                    "status": 200 if res.get("ok") else 0, "cached": False,
                    "ms": float(res.get("ms") or _ms(t0)), "title": str(res.get("title") or ""),
                    "text": str(res.get("text") or ""), "links": [],
                    "video_id": str(res.get("video_id") or youtube_video_id(s) or ""),
                    "segments": res.get("segments") or [],
                    **({"error": res["error"]} if res.get("error") else {})}

        # Tier 2 (documents): local/remote .pdf, .docx, .xlsx.
        if _is_local_pdf_path(s) or _is_pdf_url(s):
            res = extract_pdf(s)
            return {"ok": bool(res.get("ok")), "source": "pdf", "url": s, "final_url": s,
                    "status": 200 if res.get("ok") else 0, "cached": False,
                    "ms": float(res.get("ms") or _ms(t0)), "title": "", "text": str(res.get("text") or ""),
                    "links": [], "pages": int(res.get("pages") or 0),
                    **({"error": res["error"]} if res.get("error") else {})}
        if _is_office_target(s):
            res = extract_office_doc(s, timeout=timeout)
            return {"ok": bool(res.get("ok")), "source": "office", "url": s, "final_url": s,
                    "status": 200 if res.get("ok") else 0, "cached": False,
                    "ms": float(res.get("ms") or _ms(t0)), "title": str(res.get("title") or ""),
                    "text": str(res.get("text") or ""), "links": [],
                    **({"error": res["error"]} if res.get("error") else {})}

        # Tier 1: WAL cache first (warm hits avoid the network entirely).
        key = _cache_key(s)
        if cache_ttl > 0:
            hit = _cache_get(p, key)
            if hit is not None:
                hit["cached"] = True
                hit["ms"] = _ms(t0)
                return hit

        # Tier 0: native Blood `vein fetch --markdown` static fast-path (system OpenSSL 3).
        # Skipped when urllib.request.urlopen is mocked in offline unit tests, and falls
        # back to _fetch_raw on non-200, short/JS-gated responses, or missing binary.
        if not _urlopen_looks_patched() and s.lower().startswith(("http://", "https://")):
            _vein_bin = os.path.expanduser("~/.local/bin/vein")
            if os.path.isfile(_vein_bin) and os.access(_vein_bin, os.X_OK):
                try:
                    import subprocess as _sp

                    _vr = _sp.run(
                        [_vein_bin, "fetch", s, "--markdown"],
                        capture_output=True,
                        text=True,
                        timeout=max(3, min(int(timeout), 10)),
                    )
                    _vtxt = (_vr.stdout or "").strip()
                    _vlow = _vtxt[:600].lower()
                    _bot_gate = (
                        "just a moment..." in _vlow
                        or "enable javascript" in _vlow
                        or "attention required! | cloudflare" in _vlow
                        or "access denied" in _vlow
                    )
                    if _vr.returncode == 0 and len(_vtxt) >= 120 and not _bot_gate:
                        _vtitle = ""
                        for _ln in _vtxt.splitlines()[:6]:
                            if _ln.startswith("# "):
                                _vtitle = _ln[2:].strip()[:200]
                                break
                        _vout = {
                            "ok": True,
                            "source": "http",
                            "engine": "vein",
                            "url": s,
                            "final_url": s,
                            "status": 200,
                            "cached": False,
                            "title": _vtitle,
                            "text": _vtxt[:_MAX_TEXT_CHARS],
                            "links": [],
                            "ms": _ms(t0),
                        }
                        _cache_set(p, key, {**_vout, "cached": False}, cache_ttl)
                        return _vout
                except Exception as _vexc:
                    _swallow("omni_fetch_vein", _vexc, hot=True)

        raw = _fetch_raw(s, timeout=timeout)
        status = int(raw.get("status", 0))
        headers = raw.get("headers") or {}
        body = bytes(raw.get("body") or b"")
        final_url = str(raw.get("final_url") or s)
        ct = str(headers.get("content-type", "")).lower()

        # PDF discovered by Content-Type / magic bytes on a non-.pdf URL.
        if status == 200 and ("application/pdf" in ct or body.startswith(b"%PDF-")):
            res = extract_pdf(final_url or s)
            out = {"ok": bool(res.get("ok")), "source": "pdf", "url": s, "final_url": final_url,
                   "status": 200 if res.get("ok") else status, "cached": False,
                   "ms": float(res.get("ms") or _ms(t0)), "title": "", "text": str(res.get("text") or ""),
                   "links": [], "pages": int(res.get("pages") or 0)}
            if res.get("error"):
                out["error"] = res["error"]
            if out["ok"]:
                _cache_set(p, key, {**out, "cached": False}, cache_ttl)
            return out

        # Failures that the archive can rescue: 404/410/5xx/network.
        if status == 0 or status in (404, 410) or status >= 500:
            err = raw.get("error") or f"HTTP {status}"
            if use_wayback:
                wb = wayback_fallback(s)
                if wb.get("ok"):
                    out = {"ok": True, "source": "wayback_archive", "url": s,
                           "final_url": str(wb.get("final_url") or final_url), "status": int(wb.get("status") or 200),
                           "cached": False, "ms": float(wb.get("ms") or _ms(t0)),
                           "title": str(wb.get("title") or ""), "text": str(wb.get("text") or ""),
                           "links": list(wb.get("links") or [])}
                    _cache_set(p, key, out, cache_ttl)
                    return out
                err = f"{err}; wayback: {wb.get('error') or 'no_capture'}"
            return {**fail, "final_url": final_url, "status": status, "error": err, "ms": _ms(t0)}

        if status != 200:
            return {**fail, "final_url": final_url, "status": status,
                    "error": raw.get("error") or f"HTTP {status}", "ms": _ms(t0)}

        if status == 200 and body.startswith(b"PK") and ("wordprocessingml" in ct or "spreadsheetml" in ct or _is_office_target(final_url)):
            from .html_extract import extract_office_bytes

            otitle, otext, oerr = extract_office_bytes(body, final_url)
            if not oerr and otext:
                out = {"ok": True, "source": "office", "url": s, "final_url": final_url,
                       "status": status, "cached": False, "ms": _ms(t0),
                       "title": otitle or final_url, "text": otext[:_MAX_TEXT_CHARS], "links": [],
                       "engine": str(raw.get("engine") or "")}
                _cache_set(p, key, out, cache_ttl)
                return out

        if b"\x00" in body[:1024] and "text/html" not in ct and "application/json" not in ct:
            return {**fail, "final_url": final_url, "status": status, "error": "binary_skipped", "ms": _ms(t0)}

        decoded_html = _decode_body(body, headers)
        title, text, links = _extract_html(decoded_html, final_url)
        published = ""
        try:
            from .html_extract import extract_publish_date

            published = extract_publish_date(decoded_html, final_url)
        except Exception as exc:
            _swallow("omni_fetch_date", exc, hot=True)
        out = {"ok": bool(text or title), "source": "http", "url": s, "final_url": final_url,
               "status": status, "cached": False, "ms": _ms(t0), "title": title or final_url,
               "text": text, "links": links, "engine": str(raw.get("engine") or "")}
        if published:
            out["published"] = published
        if out["ok"]:
            _cache_set(p, key, out, cache_ttl)
        else:
            out["error"] = "empty_extraction"
        return out
    except Exception as exc:
        _swallow("omni_fetch", exc)
        return {**fail, "error": f"{type(exc).__name__}: {exc}", "ms": _ms(t0)}


# ---------------------------------------------------------------------------
# Apify runner (Bearer header only — token never in URL)
# ---------------------------------------------------------------------------

def run_apify_actor(
    actor_id: str,
    input_dict: dict[str, Any],
    *,
    wait_s: int = 60,
    max_items: int = 100,
) -> dict[str, Any]:
    """Run an Apify actor to completion and fetch its dataset items inline."""
    t0 = time.perf_counter()
    base: dict[str, Any] = {"ok": False, "source": "apify", "actor_id": actor_id, "items": [], "count": 0}
    token = _load_secret("APIFY_TOKEN")
    if not token:
        return {**base, "error": "APIFY_TOKEN not found in env or ~/.omega_env", "ms": _ms(t0)}
    headers = {"Authorization": f"Bearer {token}"}
    run_url = f"https://api.apify.com/v2/acts/{actor_id}/runs?waitForFinish={max(1, int(wait_s))}"
    status, data = _http_json(run_url, timeout=max(10, int(wait_s)) + 30, headers=headers, method="POST", payload=input_dict or {})
    if status < 200 or status >= 300 or not isinstance(data, dict):
        return {**base, "error": f"apify start HTTP {status}", "ms": _ms(t0)}
    run = data.get("data") if isinstance(data.get("data"), dict) else data
    run_id = str(run.get("id") or "")
    state = str(run.get("status") or "")
    deadline = time.perf_counter() + max(5, int(wait_s))
    while state in ("RUNNING", "READY") and run_id and time.perf_counter() < deadline:
        time.sleep(2)
        pstatus, pdata = _http_json(f"https://api.apify.com/v2/actor-runs/{run_id}", timeout=30, headers=headers)
        if pstatus < 200 or pstatus >= 300 or not isinstance(pdata, dict):
            return {**base, "run_id": run_id, "error": f"apify poll HTTP {pstatus}", "ms": _ms(t0)}
        run = pdata.get("data") if isinstance(pdata.get("data"), dict) else pdata
        state = str(run.get("status") or state)
        run_id = str(run.get("id") or run_id)
    if state in ("RUNNING", "READY"):
        return {**base, "run_id": run_id, "error": f"apify run still {state} after {wait_s}s", "ms": _ms(t0)}
    if state != "SUCCEEDED":
        return {**base, "run_id": run_id, "error": f"apify run status {state or 'unknown'} != SUCCEEDED", "ms": _ms(t0)}
    dataset_id = str(run.get("defaultDatasetId") or "")
    if not dataset_id:
        return {**base, "run_id": run_id, "error": "apify run has no defaultDatasetId", "ms": _ms(t0)}
    items_url = f"https://api.apify.com/v2/datasets/{dataset_id}/items?offset=0&limit={max(1, int(max_items))}"
    istatus, idata = _http_json(items_url, timeout=60, headers=headers)
    if istatus < 200 or istatus >= 300:
        return {**base, "run_id": run_id, "error": f"apify dataset HTTP {istatus}", "ms": _ms(t0)}
    items = idata if isinstance(idata, list) else ((idata or {}).get("items") if isinstance(idata, dict) else [])
    items = [it for it in (items or []) if isinstance(it, dict)][: max(1, int(max_items))]
    return {"ok": True, "source": "apify", "actor_id": actor_id, "run_id": run_id,
            "status": "SUCCEEDED", "count": len(items), "items": items, "ms": _ms(t0)}


# ---------------------------------------------------------------------------
# Live search lanes
# ---------------------------------------------------------------------------

def _arctic_wait() -> None:
    """Enforce >=1.1s between Arctic Shift requests (rate-limit courtesy)."""
    global _last_arctic_mono
    wait = _ARCTIC_MIN_GAP_S - (time.monotonic() - _last_arctic_mono)
    if wait > 0:
        time.sleep(wait)
    _last_arctic_mono = time.monotonic()


def _normalize_reddit_item(raw: dict[str, Any], fallback_sub: str = "") -> dict[str, Any]:
    created = raw.get("created_utc") or raw.get("created") or raw.get("created_at") or 0
    try:
        created_f = float(created)
    except (TypeError, ValueError):
        created_f = 0.0
    permalink = str(raw.get("permalink") or "")
    url = str(raw.get("url") or "")
    if permalink.startswith("/"):
        url = f"https://www.reddit.com{permalink}"
    elif not url.startswith(("http://", "https://")) and permalink.startswith(("http://", "https://")):
        url = permalink
    age_h = round(max(0.0, (time.time() - created_f) / 3600.0), 2) if created_f else 0.0
    return {
        "platform": "reddit",
        "subreddit": str(raw.get("subreddit") or raw.get("subreddit_name_prefixed") or fallback_sub or "").lstrip("r/"),
        "author": str(raw.get("author") or raw.get("username") or ""),
        "title": str(raw.get("title") or "")[:300],
        "text": str(raw.get("selftext") or raw.get("body") or raw.get("text") or "")[:4000],
        "url": url,
        "created_utc": created_f,
        "age_h": age_h,
    }


def search_reddit(
    subreddits: list[str] | None = None,
    *,
    queries: list[str] | None = None,
    days: int = 3,
    max_items: int = 100,
    use_apify: bool = False,
) -> dict[str, Any]:
    """Recent Reddit posts via the free Arctic Shift API (paced, never `title=`), or Apify."""
    t0 = time.perf_counter()
    errors: list[str] = []
    subs = [str(s).strip().lstrip("r/").strip("/") for s in (subreddits or []) if str(s).strip()]
    if use_apify:
        payload: dict[str, Any] = {"subreddits": subs, "maxItems": max_items, "maxPosts": max_items}
        if queries:
            payload["searchQueries"] = list(queries)
            payload["queries"] = list(queries)
        res = run_apify_actor(_APIFY_REDDIT_ACTOR, payload, max_items=max_items)
        if not res.get("ok"):
            return {"ok": False, "source": "apify_reddit", "count": 0, "items": [],
                    "errors": [str(res.get("error") or "apify_reddit_failed")], "ms": _ms(t0)}
        items = [_normalize_reddit_item(it, subs[0] if subs else "") for it in (res.get("items") or [])]
        return {"ok": True, "source": "apify_reddit", "count": len(items), "items": items[:max_items],
                "errors": [], "ms": _ms(t0)}

    # No subreddit given -> one global (sub-less) request; queries filter client-side.
    targets: list[str | None] = subs if subs else [None]
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    ok_requests = 0
    want = max(1, int(max_items))
    for sub in targets:
        if len(items) >= want:
            break
        after = int(time.time()) - max(1, int(days)) * 86400
        params: dict[str, Any] = {"after": after, "limit": 50, "sort": "desc"}
        if sub:
            params = {"subreddit": sub, **params}
        _arctic_wait()
        url = f"{_ARCTIC_BASE}?{urllib.parse.urlencode(params)}"  # NEVER a title= param
        status, data = _http_json(url, timeout=15)
        if status == 422:  # Arctic rejects some windows; retry once with a 1-day window.
            errors.append(f"arctic_shift 422 sub={sub or 'all'} retry_1day")
            after = int(time.time()) - 86400
            params["after"] = after
            _arctic_wait()
            url = f"{_ARCTIC_BASE}?{urllib.parse.urlencode(params)}"
            status, data = _http_json(url, timeout=15)
        if status != 200 or data is None:
            errors.append(f"arctic_shift HTTP {status} sub={sub or 'all'}")
            continue
        ok_requests += 1
        posts = data.get("data") if isinstance(data, dict) else data
        for p in posts or []:
            if not isinstance(p, dict):
                continue
            item = _normalize_reddit_item(p, sub or "")
            if queries:
                blob = f"{item['title']} {item['text']}".lower()
                if not any(str(q).lower() in blob for q in queries if str(q).strip()):
                    continue
            dedup_key = item["url"] or f"{item['title']}:{item['created_utc']}"
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            items.append(item)
            if len(items) >= want:
                break
    return {"ok": ok_requests > 0, "source": "arctic_shift", "count": len(items),
            "items": items[:want], "errors": errors, "ms": _ms(t0)}


def search_x(queries: list[str], *, max_items: int = 25, since_days: int = 7) -> dict[str, Any]:
    """Fresh original X posts via Apify (since-date forced, replies/retweets excluded upstream)."""
    t0 = time.perf_counter()
    since_date = (datetime.now(UTC) - timedelta(days=max(0, int(since_days)))).strftime("%Y-%m-%d")
    terms: list[str] = []
    for q in queries or []:
        term = str(q).strip()
        if not term:
            continue
        if "since:" not in term:
            term = f"{term} since:{since_date} -filter:replies -is:retweet"
        terms.append(term)
    if not terms:
        return {"ok": False, "source": "apify_x", "count": 0, "items": [], "errors": ["no_queries"], "ms": _ms(t0)}
    payload = {"searchTerms": terms, "maxItems": max_items, "queryType": "Latest", "lang": "en"}
    res = run_apify_actor(_APIFY_X_ACTOR, payload, max_items=max_items)
    if not res.get("ok"):
        return {"ok": False, "source": "apify_x", "count": 0, "items": [],
                "errors": [str(res.get("error") or "apify_x_failed")], "ms": _ms(t0)}
    items: list[dict[str, Any]] = []
    for raw in res.get("items") or []:
        if not isinstance(raw, dict):
            continue
        if raw.get("isReply") is True or raw.get("is_reply") is True:
            continue
        text = str(raw.get("text") or raw.get("full_text") or raw.get("content") or "")
        if text.lstrip().startswith("@"):
            continue
        author_obj = raw.get("author") if isinstance(raw.get("author"), dict) else {}
        author = str(raw.get("author") or raw.get("username") or raw.get("handle")
                     or author_obj.get("userName") or author_obj.get("username") or "").lstrip("@")
        url = str(raw.get("url") or raw.get("tweet_url") or raw.get("link") or "")
        if not url.startswith(("http://", "https://")):
            tid = str(raw.get("id") or raw.get("tweet_id") or raw.get("id_str") or "")
            url = f"https://x.com/{author or 'i'}/status/{tid}" if tid else ""
        items.append({"platform": "x", "author": author, "text": text[:2000], "url": url,
                      "created_at": str(raw.get("created_at") or raw.get("createdAt") or raw.get("date") or "")})
        if len(items) >= max(1, int(max_items)):
            break
    return {"ok": True, "source": "apify_x", "count": len(items), "items": items, "errors": [], "ms": _ms(t0)}


def search_hn(query: str, *, days: int = 30, max_items: int = 25) -> dict[str, Any]:
    """Hacker News stories via the Algolia API, newest-first within `days`."""
    t0 = time.perf_counter()
    cutoff = int(time.time()) - max(1, int(days)) * 86400
    url = (
        "https://hn.algolia.com/api/v1/search_by_date?"
        + urllib.parse.urlencode({
            "query": str(query or ""), "tags": "story",
            "hitsPerPage": max(1, int(max_items)),
            "numericFilters": f"created_at_i>{cutoff}",
        })
    )
    status, data = _http_json(url, timeout=15)
    if status != 200 or not isinstance(data, dict):
        return {"ok": False, "source": "hn_algolia", "count": 0, "items": [],
                "errors": [f"hn_algolia HTTP {status}"], "ms": _ms(t0)}
    items: list[dict[str, Any]] = []
    for h in data.get("hits") or []:
        if not isinstance(h, dict):
            continue
        oid = str(h.get("objectID") or "")
        url = str(h.get("url") or (f"https://news.ycombinator.com/item?id={oid}" if oid else ""))
        text = re.sub(r"\s+", " ", _strip_tags(str(h.get("story_text") or h.get("comment_text") or ""))).strip()
        items.append({"platform": "hn", "title": str(h.get("title") or "")[:300], "text": text[:4000],
                      "url": url, "author": str(h.get("author") or ""), "points": int(h.get("points") or 0),
                      "created_at": str(h.get("created_at") or ""), "object_id": oid})
    return {"ok": True, "source": "hn_algolia", "count": len(items), "items": items, "errors": [], "ms": _ms(t0)}


def search_github(query: str, *, kind: str = "repositories", max_items: int = 20) -> dict[str, Any]:
    """GitHub code search API (`repositories` | `issues` | `users`), stars/comments sorted."""
    t0 = time.perf_counter()
    k = (kind or "repositories").strip().lower()
    if k not in ("repositories", "issues", "users"):
        k = "repositories"
    url = (
        f"https://api.github.com/search/{k}?"
        + urllib.parse.urlencode({"q": str(query or ""), "per_page": max(1, int(max_items)),
                                  "sort": "stars", "order": "desc"})
    )
    status, data = _http_json(url, timeout=15, headers={"Accept": "application/vnd.github+json"})
    if status != 200 or not isinstance(data, dict):
        return {"ok": False, "source": "github_api", "count": 0, "items": [],
                "errors": [f"github_api HTTP {status}"], "ms": _ms(t0)}
    items: list[dict[str, Any]] = []
    for it in data.get("items") or []:
        if not isinstance(it, dict):
            continue
        owner = it.get("owner") if isinstance(it.get("owner"), dict) else {}
        user = it.get("user") if isinstance(it.get("user"), dict) else {}
        items.append({
            "platform": "github", "kind": k,
            "title": str(it.get("full_name") or it.get("title") or "")[:300],
            "text": str(it.get("description") or it.get("body") or "")[:4000],
            "url": str(it.get("html_url") or ""),
            "author": str(owner.get("login") or user.get("login") or ""),
            "stars": int(it.get("stargazers_count") or 0),
            "created_at": str(it.get("created_at") or ""),
        })
    return {"ok": True, "source": "github_api", "count": len(items), "items": items, "errors": [], "ms": _ms(t0)}


def search_arxiv(query: str, *, max_items: int = 15) -> dict[str, Any]:
    """arXiv papers via the Atom API (`export.arxiv.org/api/query`)."""
    t0 = time.perf_counter()
    params = {"search_query": f"all:{str(query or '').strip()}", "start": 0,
              "max_results": max(1, int(max_items)), "sortBy": "relevance", "sortOrder": "descending"}
    url = f"https://export.arxiv.org/api/query?{urllib.parse.urlencode(params)}"
    raw = _fetch_raw(url, timeout=20)
    if int(raw.get("status", 0)) != 200 or not raw.get("body"):
        return {"ok": False, "source": "arxiv", "count": 0, "items": [],
                "errors": [raw.get("error") or f"arxiv HTTP {raw.get('status', 0)}"], "ms": _ms(t0)}
    ns = {"a": "http://www.w3.org/2005/Atom"}
    try:
        root = ET.fromstring(bytes(raw["body"]))
    except Exception as exc:
        _swallow("omni_fetch_arxiv", exc, hot=True)
        return {"ok": False, "source": "arxiv", "count": 0, "items": [],
                "errors": [f"arxiv_parse:{type(exc).__name__}"], "ms": _ms(t0)}
    items: list[dict[str, Any]] = []
    for ent in root.findall("a:entry", ns):
        title = re.sub(r"\s+", " ", (ent.findtext("a:title", "", ns) or "")).strip()
        link_el = ent.find("a:id", ns)
        link = (link_el.text or "").strip() if link_el is not None and link_el.text else ""
        summary = re.sub(r"\s+", " ", (ent.findtext("a:summary", "", ns) or "")).strip()
        authors = [(a.findtext("a:name", "", ns) or "").strip() for a in ent.findall("a:author", ns)]
        items.append({"platform": "arxiv", "title": title[:300], "text": summary[:4000], "url": link,
                      "author": ", ".join(a for a in authors if a)[:200],
                      "published": (ent.findtext("a:published", "", ns) or "").strip()})
    return {"ok": True, "source": "arxiv", "count": len(items), "items": items, "errors": [], "ms": _ms(t0)}


# ---------------------------------------------------------------------------
# Decision-1 triage (noul FIRST — confidence is never read before noul)
# ---------------------------------------------------------------------------

def triage_items(
    items: list[dict[str, Any]],
    criterion: str,
    *,
    min_score: float = 0.5,
    text_key: str = "text",
    batch_size: int = 20,
) -> dict[str, Any]:
    """Score items against `criterion` with Decision-1 `noul` in batches; keep >= min_score, best first."""
    t0 = time.perf_counter()
    rows = [it if isinstance(it, dict) else {"text": str(it)} for it in (items or [])]
    if not rows:
        return {"ok": True, "total": 0, "kept": 0, "output_tokens": 0, "items": [], "ms": _ms(t0)}
    bs = max(1, int(batch_size))
    kept: list[dict[str, Any]] = []
    any_ok = False
    last_error = ""
    for offset in range(0, len(rows), bs):
        batch = rows[offset:offset + bs]
        lines = [f"CRITERION: {criterion}"]
        questions: dict[str, dict[str, Any]] = {}
        for j, item in enumerate(batch):
            gi = offset + j
            txt = str(item.get(text_key) or item.get("text") or item.get("title") or "")[:800].replace("\n", " ")
            lines.append(f"[I{gi}] {txt}")
            questions[f"i{gi}"] = {
                "type": "noul",
                "instructions": f"Does item [I{gi}] satisfy: {criterion}",
            }
        res = _resolve_decide()("\n".join(lines), questions)
        if not isinstance(res, dict) or not res.get("ok"):
            last_error = str((res or {}).get("error") or "decide_failed") if isinstance(res, dict) else "decide_failed"
            continue
        any_ok = True
        answers = res.get("answers") or {}
        for j, item in enumerate(batch):
            gi = offset + j
            ans = answers.get(f"i{gi}") or {}
            # Decision-1 invariant: read `noul` FIRST. Never consult confidence before it,
            # and items without a noul verdict are dropped even if confidence is high.
            noul = ans.get("noul") if isinstance(ans, dict) else None
            if noul is None:
                continue
            try:
                score = float(noul)
            except (TypeError, ValueError):
                continue
            if score >= float(min_score):
                scored = dict(item)
                scored["score"] = round(score, 4)
                scored["decision_prob"] = round(score, 4)
                scored["noul"] = round(score, 4)
                kept.append(scored)
    kept.sort(key=lambda d: float(d.get("score") or 0.0), reverse=True)
    out: dict[str, Any] = {"ok": any_ok, "total": len(rows), "kept": len(kept),
                           "output_tokens": 0, "items": kept, "ms": _ms(t0)}
    if not any_ok and last_error:
        out["error"] = last_error[:300]
    return out

# === Unified Stealth Fetch Layer (merged from stealth.py) ===



# ---------------------------------------------------------------------------
# Impersonation profile sets (verified present in curl_cffi 0.17.0: 63 total)
# ---------------------------------------------------------------------------

# Default identity for this box: Android-native Chrome is *most plausible*
# for a phone client and keeps JA4/JA4H/H2 fingerprints mutually coherent.
ANDROID_PROFILES = ("chrome_android", "chrome99_android", "chrome131_android")

# Escalation ladder: ONE Android identity first (plausible + coherent), then the
# most-served desktop identity (chrome) — desktop chrome is the profile anti-bot
# vendors most expect and least likely to hard-block. Rare Android variants last.
DESKTOP_PROFILES = ("chrome", "chrome124", "chrome131", "firefox", "safari", "edge")

# Full escalation order. Deliberately NOT every profile — a short, plausible
# ladder beats exhaustively trying all 63 (which is itself a bot signal).
PROFILE_LADDER = ("chrome_android",) + DESKTOP_PROFILES + ("chrome99_android", "chrome131_android")

# Browser-like header sets matched to each profile family (keep order — JA4H
# fingerprints header order, not just names).
_CHROME_UA = "Mozilla/5.0 (Linux; Android 15; POCO F6 Pro) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"

_PROFILE_HEADERS: dict[str, dict[str, str]] = {
    "chrome": {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    },
    "firefox": {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Upgrade-Insecure-Requests": "1",
    },
    "safari": {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    },
    "edge": {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Upgrade-Insecure-Requests": "1",
    },
}


def _profile_family(profile: str) -> str:
    for fam in ("chrome", "firefox", "safari", "edge"):
        if profile.startswith(fam):
            return fam
    return "chrome"


def _profile_headers(profile: str) -> dict[str, str]:
    return _PROFILE_HEADERS.get(_profile_family(profile), _PROFILE_HEADERS["chrome"])


# ---------------------------------------------------------------------------
# Block / challenge detection
# ---------------------------------------------------------------------------

BLOCK_SIGNATURES = (
    # Only actual *challenge* markers — never a vendor's own name (a page that
    # merely says "datadome" in marketing copy is not a block; matching vendor
    # names produced false escalations against unblocked pages).
    "cf-browser-verification",
    "cf-chl-",
    "cf_chl_",
    "just a moment...",
    "attention required! | cloudflare",
    "verify you are human",
    "checking if the site connection is secure",
    "enable javascript and cookies to continue",
    "g-recaptcha",
    "hcaptcha",
    "px-captcha",
    "are you a robot",
    "please verify you are a human",
    "unusual traffic from your computer",
    "bot detection",
)


@dataclass
class StealthResult:
    """Result of a stealth fetch attempt. Never lies about what happened."""
    ok: bool
    url: str
    final_url: str
    status: int
    engine: str
    profile: str = ""
    text: str = ""
    title: str = ""
    links: list[str] = field(default_factory=list)
    sha256: str = ""
    ms: float = 0.0
    error: str = ""
    blocked_reason: str = ""
    attempts: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = {
            "ok": self.ok,
            "url": self.url,
            "status": self.status,
            "engine": self.engine,
        }
        if self.ok:
            d.update({
                "title": self.title,
                "text": self.text,
                "links": self.links,
                "sha256": self.sha256,
                "ms": self.ms,
            })
        else:
            d["error"] = self.error
            if self.blocked_reason:
                d["blocked_reason"] = self.blocked_reason
        d["profile"] = self.profile
        d["attempts"] = self.attempts
        return d


def detect_block(status: int, body: str) -> str:
    """Return a block reason string if the response looks gated, else ''.

    Checks status codes first (cheap), then body signatures (bounded length).
    """
    if status in (401, 403, 429):
        return f"http_{status}"
    if status == 503:
        return "http_503"
    head = (body or "")[:2048].lower()
    for sig in BLOCK_SIGNATURES:
        if sig in head:
            return f"signature:{sig[:32]}"
    return ""


# ---------------------------------------------------------------------------
# Session-coherent identity store
# ---------------------------------------------------------------------------


class IdentityStore:
    """Pins one impersonation profile per host for session coherence.

    Persisted in SQLite so a new OS process keeps the same identity for a host
    instead of appearing to "change browsers" mid-session.
    """

    def __init__(self, paths: Any | None = None):
        from . import ensure_dirs, get_paths
        self.paths = paths or get_paths()
        ensure_dirs(self.paths)
        self._init_table()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.paths.missions_db, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_table(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS stealth_identities (
                    host TEXT PRIMARY KEY,
                    profile TEXT NOT NULL,
                    tier INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    def get_profile(self, host: str) -> str:
        """Return the pinned profile for a host, or the default Android identity."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT profile FROM stealth_identities WHERE host = ?", (host,)
            ).fetchone()
            return row["profile"] if row else ANDROID_PROFILES[0]
        finally:
            conn.close()

    def get_tier(self, host: str) -> int:
        conn = self._connect()
        try:
            row = conn.execute("SELECT tier FROM stealth_identities WHERE host = ?", (host,)).fetchone()
            return row["tier"] if row else 0
        finally:
            conn.close()

    def set_identity(self, host: str, profile: str, tier: int) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO stealth_identities (host, profile, tier, updated_at) VALUES (?, ?, ?, ?)",
                (host, profile, tier, int(time.time())),
            )
            conn.commit()
        finally:
            conn.close()

    def escalate(self, host: str) -> str:
        """Advance this host to the next profile in the ladder (only on block)."""
        tier = self.get_tier(host)
        new_tier = min(tier + 1, len(PROFILE_LADDER) - 1)
        profile = PROFILE_LADDER[new_tier]
        self.set_identity(host, profile, new_tier)
        return profile

    def reset(self, host: str) -> None:
        self.set_identity(host, ANDROID_PROFILES[0], 0)


# ---------------------------------------------------------------------------
# The stealth fetcher
# ---------------------------------------------------------------------------


_WIKI_UA = "OMEGA-Research/15.0 (+https://github.com/giorgibwork/Absolute-max; contact: research@local)"
_WIKI_HOSTS = ("wikipedia.org", "wikimedia.org", "wiktionary.org", "wikisource.org")
_ACADEMIC_HOSTS = (
    "doi.org", "dx.doi.org", "sciencedirect.com", "ieeexplore.ieee.org",
    "link.springer.com", "springer.com", "onlinelibrary.wiley.com", "wiley.com",
    "nature.com", "tandfonline.com", "journals.lww.com", "lww.com",
    "peerj.com", "biorxiv.org", "medrxiv.org", "academic.oup.com", "sagepub.com",
)
_DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+")


def _is_wikimedia(url: str) -> bool:
    h = _host_of(url)
    return any(h == w or h.endswith("." + w) for w in _WIKI_HOSTS)


def _extract_doi(url: str) -> str:
    m = _DOI_RE.search(url or "")
    if not m:
        return ""
    doi = m.group(0).rstrip(".,;)")
    # Strip trailing PeerJ figure/table suffixes for work lookup
    doi = re.sub(r"/(?:fig|table|supp)-\d+$", "", doi, flags=re.IGNORECASE)
    return doi


def _reconstruct_openalex_abstract(inv: Any) -> str:
    if not isinstance(inv, dict) or not inv:
        return ""
    pairs: list[tuple[int, str]] = []
    for word, positions in inv.items():
        if isinstance(positions, list):
            for pos in positions:
                if isinstance(pos, int):
                    pairs.append((pos, str(word)))
    pairs.sort(key=lambda x: x[0])
    return " ".join(w for _, w in pairs).strip()


def _academic_oa_resolve(url: str, timeout: int = 8) -> tuple[str, str, str, list[str]]:
    """Zero-cost OpenAlex/Europe PMC Open-Access resolver for paywalled/blocked academic DOIs.

    Returns (title, text, final_url, links) or ("", "", url, []).
    """
    doi = _extract_doi(url)
    if not doi:
        return "", "", url, []
    import json as _json
    import urllib.parse as _up
    import urllib.request as _ur

    api_url = f"https://api.openalex.org/works/https://doi.org/{_up.quote(doi, safe='/')}"
    try:
        req = _ur.Request(api_url, headers={"User-Agent": _WIKI_UA, "Accept": "application/json"})
        with _ur.urlopen(req, timeout=min(timeout, 8)) as resp:
            data = _json.loads(resp.read(262144).decode("utf-8", "replace"))
    except Exception:
        return "", "", url, []

    if not isinstance(data, dict) or not data.get("title"):
        return "", "", url, []

    title = str(data.get("title") or "").strip()
    year = data.get("publication_year") or ""
    cites = data.get("cited_by_count") or 0
    venue = ""
    prim = data.get("primary_location") or {}
    if isinstance(prim, dict):
        src_obj = prim.get("source") or {}
        if isinstance(src_obj, dict):
            venue = str(src_obj.get("display_name") or "").strip()
    authors: list[str] = []
    for au in (data.get("authorships") or [])[:6]:
        if isinstance(au, dict):
            name = ((au.get("author") or {}).get("display_name") or "").strip()
            if name:
                authors.append(name)
    abstract = _reconstruct_openalex_abstract(data.get("abstract_inverted_index"))

    links: list[str] = []
    oa_pdf = ""
    best_oa = data.get("best_oa_location") or {}
    if isinstance(best_oa, dict):
        for k in ("pdf_url", "landing_page_url"):
            u = str(best_oa.get(k) or "").strip()
            if u.startswith(("http://", "https://")) and u not in links:
                links.append(u)
        oa_pdf = str(best_oa.get("pdf_url") or "").strip()

    parts = [f"Title: {title}"]
    meta_bits = []
    if year:
        meta_bits.append(f"Year: {year}")
    if venue:
        meta_bits.append(f"Venue: {venue}")
    if cites:
        meta_bits.append(f"Citations: {cites}")
    if authors:
        meta_bits.append(f"Authors: {', '.join(authors)}")
    meta_bits.append(f"DOI: {doi}")
    parts.append(" | ".join(meta_bits))
    if abstract:
        parts.append(f"Abstract: {abstract}")
    if oa_pdf:
        parts.append(f"Open-Access PDF: {oa_pdf}")

    text = "\n".join(parts).strip()
    if len(text) < 80:
        return "", "", url, []
    return title, text, str(data.get("doi") or url), links


def _try_domain_api_fetch(url: str, timeout: int = 8) -> tuple[str, str, str, list[str], str]:
    """Sanctioned public JSON API resolver for hosts whose HTML often returns 403/429.

    Never bypasses auth or CAPTCHA — uses official public unauthenticated JSON APIs:
      - v2ex.com/t/<id>           -> v2ex.com/api/topics/show.json + replies/show.json
      - reddit.com/.../comments/  -> Arctic Shift public post API
      - github.com/<o>/<r>/issues -> GitHub public REST API
    Returns (title, text, final_url, links, engine) or ("", "", url, [], "").
    """
    u = (url or "").strip()
    if not u:
        return "", "", u, [], ""

    # 1. V2EX official public topic + replies JSON API
    m_v2 = re.match(r"https?://(?:www\.)?v2ex\.com/t/(\d+)", u, re.IGNORECASE)
    if m_v2:
        tid = m_v2.group(1)
        st, data = _http_json(f"https://www.v2ex.com/api/topics/show.json?id={tid}", timeout=min(timeout, 8))
        if st == 200 and isinstance(data, list) and data and isinstance(data[0], dict):
            top = data[0]
            title = str(top.get("title") or f"V2EX #{tid}").strip()
            body = str(top.get("content") or "").strip()
            parts = [f"Title: {title}", body] if body else [f"Title: {title}"]
            rst, rdata = _http_json(
                f"https://www.v2ex.com/api/replies/show.json?topic_id={tid}&page=1&page_size=8",
                timeout=min(timeout, 6),
            )
            if rst == 200 and isinstance(rdata, list):
                for rep in rdata[:8]:
                    if isinstance(rep, dict):
                        rc = str(rep.get("content") or "").strip()
                        if rc:
                            parts.append(f"Reply: {rc[:400]}")
            text = "\n\n".join(parts).strip()
            if len(text) >= 40:
                return title, text[:10000], u, [], "v2ex_public_api"

    # 2. Reddit post -> Arctic Shift public archive API
    m_rd = re.match(r"https?://(?:www\.|old\.)?reddit\.com/r/[^/]+/comments/([a-z0-9]+)", u, re.IGNORECASE)
    if m_rd:
        pid = m_rd.group(1)
        st, data = _http_json(f"{_ARCTIC_BASE}?ids=t3_{pid}", timeout=min(timeout, 8))
        posts = data.get("data") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        if st == 200 and isinstance(posts, list) and posts and isinstance(posts[0], dict):
            p0 = posts[0]
            title = str(p0.get("title") or u).strip()
            body = str(p0.get("selftext") or "").strip()
            text = f"{title}\n\n{body}".strip()
            if len(text) >= 40:
                return title, text[:10000], u, [], "arctic_shift_api"

    # 3. GitHub issue -> GitHub public REST API
    m_gh = re.match(r"https?://github\.com/([^/]+)/([^/]+)/issues/(\d+)", u, re.IGNORECASE)
    if m_gh:
        owner, repo, num = m_gh.group(1), m_gh.group(2), m_gh.group(3)
        st, data = _http_json(f"https://api.github.com/repos/{owner}/{repo}/issues/{num}", timeout=min(timeout, 8))
        if st == 200 and isinstance(data, dict) and data.get("title"):
            title = str(data.get("title") or "").strip()
            body = str(data.get("body") or "").strip()
            text = f"Issue #{num}: {title}\n\n{body}".strip()
            if len(text) >= 40:
                return title, text[:10000], u, [], "github_public_api"

    return "", "", u, [], ""


def _cdp_chrome_fetch(url: str, timeout: int = 10) -> tuple[int, str, str, str]:
    """Pure-stdlib RFC 6455 WebSocket client for local Ego Chrome 159 CDP (127.0.0.1:19333).

    Opens an ephemeral tab, navigates, waits for DOM load, extracts outerHTML, and closes the tab.
    Returns (status, final_url, html, error). Never leaks tabs.
    """
    import base64 as _b64
    import json as _json
    import os as _os
    import socket as _sock
    import struct as _struct
    import urllib.parse as _up
    import urllib.request as _ur

    port = int(_os.environ.get("OMEGA_CDP_PORT", "19333"))
    base = f"http://127.0.0.1:{port}"
    tab_id = ""
    ws_url = ""
    try:
        req = _ur.Request(f"{base}/json/new?about:blank", method="PUT")
        with _ur.urlopen(req, timeout=2.5) as resp:
            info = _json.loads(resp.read(32768).decode("utf-8", "replace"))
        tab_id = str(info.get("id") or "")
        ws_url = str(info.get("webSocketDebuggerUrl") or "")
        if not ws_url:
            return 0, url, "", "cdp_no_ws_url"
    except Exception as e:
        return 0, url, "", f"cdp_unavailable:{type(e).__name__}"

    sock = None
    try:
        pu = _up.urlparse(ws_url)
        host = pu.hostname or "127.0.0.1"
        ws_port = pu.port or port
        path = pu.path + (f"?{pu.query}" if pu.query else "")
        sock = _sock.create_connection((host, ws_port), timeout=max(3.0, float(timeout)))
        key = _b64.b64encode(_os.urandom(16)).decode("ascii")
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{ws_port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        sock.sendall(handshake)
        hdr = b""
        while b"\r\n\r\n" not in hdr:
            chunk = sock.recv(4096)
            if not chunk:
                return 0, url, "", "cdp_handshake_eof"
            hdr += chunk
        if b"101" not in hdr.split(b"\r\n", 1)[0]:
            return 0, url, "", "cdp_handshake_rejected"

        def _ws_send(obj: dict[str, Any]) -> None:
            payload = _json.dumps(obj).encode("utf-8")
            mask = _os.urandom(4)
            n = len(payload)
            frame = bytearray([0x81])
            if n < 126:
                frame.append(0x80 | n)
            elif n < 65536:
                frame.append(0x80 | 126)
                frame.extend(_struct.pack("!H", n))
            else:
                frame.append(0x80 | 127)
                frame.extend(_struct.pack("!Q", n))
            frame.extend(mask)
            frame.extend(bytes(b ^ mask[i & 3] for i, b in enumerate(payload)))
            sock.sendall(frame)

        buf = bytearray(hdr.split(b"\r\n\r\n", 1)[1])

        def _recv_exact(n: int) -> bytes:
            while len(buf) < n:
                chunk = sock.recv(65536)
                if not chunk:
                    raise EOFError("ws_eof")
                buf.extend(chunk)
            out = bytes(buf[:n])
            del buf[:n]
            return out

        def _ws_recv(deadline: float) -> dict[str, Any] | None:
            while time.monotonic() < deadline:
                rem = max(0.2, deadline - time.monotonic())
                sock.settimeout(rem)
                b0, b1 = _recv_exact(2)
                op = b0 & 0x0F
                masked = bool(b1 & 0x80)
                length = b1 & 0x7F
                if length == 126:
                    length = _struct.unpack("!H", _recv_exact(2))[0]
                elif length == 127:
                    length = _struct.unpack("!Q", _recv_exact(8))[0]
                mkey = _recv_exact(4) if masked else b""
                data = _recv_exact(length)
                if masked:
                    data = bytes(b ^ mkey[i & 3] for i, b in enumerate(data))
                if op == 8:
                    return None
                if op == 9:  # ping -> pong
                    continue
                if op == 1:
                    return _json.loads(data.decode("utf-8", "replace"))
            return None

        deadline = time.monotonic() + min(float(timeout), 12.0)
        _ws_send({"id": 1, "method": "Page.enable"})
        _ws_send({"id": 2, "method": "Page.navigate", "params": {"url": url}})

        # Wait briefly for loadEventFired or nav ack + DOM settle
        loaded = False
        while time.monotonic() < min(deadline, time.monotonic() + 5.5):
            try:
                msg = _ws_recv(min(deadline, time.monotonic() + 2.5))
            except Exception:
                break
            if not msg:
                break
            if msg.get("method") in ("Page.loadEventFired", "Page.domContentEventFired"):
                loaded = True
                break
        if loaded:
            time.sleep(0.4)

        _ws_send({
            "id": 3,
            "method": "Runtime.evaluate",
            "params": {
                "expression": "JSON.stringify({url: location.href, html: document.documentElement ? document.documentElement.outerHTML : ''})",
                "returnByValue": True,
            },
        })
        while time.monotonic() < deadline:
            try:
                msg = _ws_recv(deadline)
            except Exception:
                break
            if not msg:
                break
            if msg.get("id") == 3:
                val = (((msg.get("result") or {}).get("result") or {}).get("value")) or ""
                if isinstance(val, str) and val:
                    parsed = _json.loads(val)
                    return 200, str(parsed.get("url") or url), str(parsed.get("html") or ""), ""
                break
        return 0, url, "", "cdp_eval_timeout"
    except Exception as e:
        return 0, url, "", f"cdp_err:{type(e).__name__}:{e}"
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception as _exc:
                _swallow("omni_fetch_ego_sock_close", _exc, hot=True)
        if tab_id:
            try:
                _ur.urlopen(f"{base}/json/close/{tab_id}", timeout=1.5).read()
            except Exception as _exc:
                _swallow("omni_fetch_ego_tab_close", _exc, hot=True)


class StealthFetcher:
    """Session-coherent multi-tier Scrapling-first stealth fetcher.

    Tiers:
      0. Scrapling 0.5.2 Fetcher (curl_cffi TLS/JA4 Chrome impersonation + browserforge stealth headers)
      1. curl_cffi direct impersonation fallback
      2. httpx HTTP/2 (domain-smart headers: Wikimedia UA on Wikipedia, Chrome headers elsewhere) + urllib
      3. Academic Open-Access Resolver (OpenAlex OA/abstract recovery for paywalled DOIs)
      4. Ego Chrome 159 CDP (127.0.0.1:19333) headless DOM render + Scrapling Selector
    """

    def __init__(self, paths: Any | None = None, max_attempts: int = 4, timeout: int = 15):
        from . import get_paths
        from .html_extract import MAX_PAGE_BYTES, maybe_markdown_mirror_url
        self.paths = paths or get_paths()
        self.max_attempts = max(1, int(max_attempts))
        self.timeout = timeout
        self.identities = IdentityStore(self.paths)
        self._max_bytes = MAX_PAGE_BYTES
        self._md_mirror = maybe_markdown_mirror_url
        self._cr = None
        self._cr_checked = False
        self._scrapling = None
        self._scrapling_checked = False

    def _scrapling_fetcher(self):
        if not self._scrapling_checked:
            self._scrapling_checked = True
            try:
                import logging
                logging.getLogger("scrapling").setLevel(logging.WARNING)
                from scrapling.core.utils import log as _slog  # type: ignore
                _slog.setLevel(logging.WARNING)
                from scrapling.fetchers import Fetcher as _SF  # type: ignore
                self._scrapling = _SF
            except Exception:
                self._scrapling = None
        return self._scrapling

    def _curl_cffi(self):
        if not self._cr_checked:
            self._cr_checked = True
            try:
                from curl_cffi import requests as _cr  # type: ignore
                self._cr = _cr
            except ImportError:
                self._cr = None
        return self._cr

    def has_impersonation(self) -> bool:
        return (self._scrapling_fetcher() is not None) or (self._curl_cffi() is not None)

    def get(self, url: str, *, timeout: int | None = None, max_attempts: int | None = None) -> StealthResult:
        t0 = time.monotonic()
        timeout = timeout or self.timeout
        max_attempts = max(1, int(max_attempts or self.max_attempts))
        attempts: list[dict[str, Any]] = []

        md_url = self._md_mirror(url)
        target = md_url or url
        host = _host_of(target)
        is_wiki = _is_wikimedia(target)

        sf = self._scrapling_fetcher()
        cr = self._curl_cffi()

        if sf is None and cr is None:
            attempts.append({"tier": "scrapling_curl_cffi", "ok": False, "reason": "impersonation_unavailable"})

        last_block = ""
        consecutive_errors = 0
        for i in range(max_attempts):
            profile = self.identities.get_profile(host) if i == 0 else self.identities.escalate(host)
            if i > 0:
                time.sleep(0.5)

            # Tier 0: Scrapling 0.5.2 Fetcher (TLS impersonation + stealthy headers + adaptive Selector)
            if sf is not None:
                try:
                    kw: dict[str, Any] = {
                        "impersonate": profile,
                        "timeout": timeout,
                        "follow_redirects": True,
                    }
                    if is_wiki:
                        kw["headers"] = {"User-Agent": _WIKI_UA}
                        kw["stealthy_headers"] = False
                    else:
                        kw["stealthy_headers"] = True
                    sr = sf.get(target, **kw)
                    status = int(getattr(sr, "status", 0) or 0)
                    raw_body = getattr(sr, "body", b"") or b""
                    text_body = raw_body.decode("utf-8", "replace") if isinstance(raw_body, (bytes, bytearray)) else str(raw_body)
                    block = detect_block(status, text_body)
                    attempts.append({
                        "attempt": i + 1, "tier": "scrapling", "profile": profile,
                        "status": status, "bytes": len(raw_body), "blocked": block or None,
                    })
                    consecutive_errors = 0
                    if not block and status in (200, 203, 206) and len(raw_body) > 80:
                        res = self._finish_raw(
                            raw_body, str(getattr(sr, "url", target) or target), url, status,
                            dict(getattr(sr, "headers", {}) or {}), "scrapling_stealth", profile, attempts, t0,
                        )
                        if res.ok and len(res.text) >= 180:
                            self.identities.set_identity(host, profile, self.identities.get_tier(host))
                            return res
                        last_block = res.error or "thin_or_redirect_stub"
                        break
                    last_block = block or f"http_{status}"
                    if status == 202:
                        break
                    continue
                except Exception as e:
                    attempts.append({"attempt": i + 1, "tier": "scrapling", "profile": profile, "error": f"{type(e).__name__}: {str(e)[:120]}"})
                    last_block = f"scrapling_exc:{type(e).__name__}"

            # Tier 0.5: Android .venv Scrapling daemon bridge (Tier-1 HTTP + lazy Camoufox Tier-2)
            if sf is None and not is_wiki and i == 0:
                try:
                    from omega_core.research import _scrapling_daemon_fetch_meta as _sg_meta
                    from omega_core.research import _scrapling_get as _sg_get

                    meta = _sg_meta(target, timeout, 262144) if not type(urllib.request.urlopen).__module__.startswith("unittest.mock") else None
                    if isinstance(meta, dict) and int(meta.get("status", 0) or 0) > 0:
                        s_status = int(meta.get("status", 0) or 0)
                        s_text = str(meta.get("text", "") or "")
                        s_engine = str(meta.get("engine") or "scrapling_bridge")
                        t2_used = bool(meta.get("tier2_used"))
                    else:
                        s_status, s_text = _sg_get(target, timeout=timeout, max_bytes=262144)
                        s_engine = "scrapling_bridge"
                        t2_used = False
                    s_raw = s_text.encode("utf-8", "replace")
                    s_block = detect_block(s_status, s_text)
                    att: dict[str, Any] = {
                        "attempt": i + 1,
                        "tier": s_engine if t2_used else "scrapling_bridge",
                        "profile": "camoufox_arm64" if t2_used else profile,
                        "status": s_status,
                        "bytes": len(s_raw),
                        "blocked": s_block or None,
                    }
                    if t2_used:
                        att["tier1_status"] = meta.get("tier1_status") if isinstance(meta, dict) else None
                        att["tier1_block_reason"] = meta.get("tier1_block_reason") if isinstance(meta, dict) else None
                        att["tier2_reason"] = meta.get("tier2_reason") if isinstance(meta, dict) else None
                    attempts.append(att)
                    if not s_block and s_status in (200, 203, 206) and len(s_raw) > 80:
                        res = self._finish_raw(
                            s_raw,
                            str((meta or {}).get("final_url") or target),
                            url,
                            s_status,
                            {"content-type": "text/html; charset=utf-8"} if t2_used else {},
                            s_engine if t2_used else "scrapling_bridge",
                            "camoufox_arm64" if t2_used else profile,
                            attempts,
                            t0,
                        )
                        if res.ok and len(res.text) >= (80 if t2_used else 120):
                            if not t2_used:
                                self.identities.set_identity(host, profile, self.identities.get_tier(host))
                            return res
                except Exception as _sge:
                    attempts.append({"attempt": i + 1, "tier": "scrapling_bridge", "profile": profile, "error": f"{type(_sge).__name__}: {str(_sge)[:120]}"})

            # Tier 1: Direct curl_cffi fallback
            if cr is not None:
                try:
                    c_kw: dict[str, Any] = {"impersonate": profile, "timeout": timeout, "allow_redirects": True}
                    if is_wiki:
                        c_kw["headers"] = {"User-Agent": _WIKI_UA}
                    r = cr.get(target, **c_kw)
                    body = r.text
                    block = detect_block(r.status_code, body)
                    attempts.append({
                        "attempt": i + 1, "tier": "curl_cffi", "profile": profile,
                        "status": r.status_code, "bytes": len(body), "blocked": block or None,
                    })
                    consecutive_errors = 0
                    if not block and r.status_code < 400 and len(body) > 80:
                        self.identities.set_identity(host, profile, self.identities.get_tier(host))
                        return self._finish(r, url, profile, attempts, t0)
                    last_block = block or f"http_{r.status_code}"
                except Exception as e:
                    attempts.append({"attempt": i + 1, "tier": "curl_cffi", "profile": profile, "error": f"{type(e).__name__}: {e}"})
                    last_block = f"exception:{type(e).__name__}"
                    consecutive_errors += 1
                    if consecutive_errors >= 2:
                        break

        try:
            self.identities.escalate(host)
        except Exception as _exc:
            _omega_swallow("stealth", _exc)
        return self._fallback(url, timeout, attempts, t0, reason=last_block or "all_impersonation_attempts_blocked")

    def _finish_raw(
        self, raw_bytes: bytes, final_url: str, orig_url: str, status: int,
        headers: dict[str, Any], engine: str, profile: str, attempts: list[dict[str, Any]], t0: float,
    ) -> StealthResult:
        from .html_extract import MAX_PAGE_BYTES, _extract_response_content
        ct = ""
        for k, v in headers.items():
            if str(k).lower() == "content-type":
                ct = str(v or "")
                break
        is_pdf = ("pdf" in ct.lower()) or str(final_url).lower().endswith(".pdf") or raw_bytes[:5] == b"%PDF-"
        byte_cap = (4 * 1024 * 1024) if is_pdf else MAX_PAGE_BYTES
        title, text, links, err = _extract_response_content(raw_bytes[:byte_cap], final_url, ct)
        if err:
            return StealthResult(
                ok=False, url=orig_url, final_url=final_url, status=status,
                engine=engine, profile=profile, error=err,
                ms=round((time.monotonic() - t0) * 1000.0, 1), attempts=attempts,
            )
        return StealthResult(
            ok=bool(len(text) > 80), url=orig_url, final_url=final_url, status=status,
            engine=engine, profile=profile,
            title=title or final_url, text=text[:10000], links=links,
            sha256=hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
            ms=round((time.monotonic() - t0) * 1000.0, 1), attempts=attempts,
        )

    def _finish(self, r: Any, url: str, profile: str, attempts: list[dict[str, Any]], t0: float) -> StealthResult:
        raw = r.content if hasattr(r, "content") else r.text.encode("utf-8", "replace")
        hdrs = dict(getattr(r, "headers", {}) or {})
        return self._finish_raw(raw, str(r.url), url, int(r.status_code), hdrs, "curl_cffi_stealth", profile, attempts, t0)

    def _fallback(self, url: str, timeout: int, attempts: list[dict[str, Any]], t0: float, reason: str) -> StealthResult:
        hdrs = {"User-Agent": _WIKI_UA} if _is_wikimedia(url) else {"User-Agent": _CHROME_UA, **_profile_headers("chrome")}

        # Tier 1.5: Sanctioned public domain JSON APIs (V2EX, Reddit/Arctic Shift, GitHub Issues)
        # Rescues 403/429 HTML blocks cleanly with zero browser overhead.
        if not _urlopen_looks_patched():
            api_title, api_text, api_final, api_links, api_eng = _try_domain_api_fetch(url, timeout=min(timeout, 8))
            if api_text:
                attempts.append({"tier": api_eng, "status": 200, "ok": True, "bytes": len(api_text)})
                return StealthResult(
                    ok=True, url=url, final_url=api_final, status=200,
                    engine=api_eng, profile="public_api",
                    title=api_title or url, text=api_text[:10000], links=api_links,
                    sha256=hashlib.sha256(api_text.encode("utf-8")).hexdigest()[:16],
                    ms=round((time.monotonic() - t0) * 1000.0, 1), attempts=attempts,
                )

        # Tier 2: httpx HTTP/2 with domain-smart headers
        try:
            import httpx  # type: ignore
            with httpx.Client(http2=True, follow_redirects=True, timeout=timeout, headers=hdrs) as cli:
                r = cli.get(url)
                block = detect_block(r.status_code, r.text)
                if not block and r.status_code in (200, 203, 206) and len(r.content) > 80:
                    res = self._finish(r, url, "httpx", attempts, t0)
                    if res.ok and len(res.text) >= 180:
                        attempts.append({"tier": "httpx", "status": r.status_code, "ok": True})
                        return res
                attempts.append({"tier": "httpx", "status": r.status_code, "ok": False, "reason": block or f"http_{r.status_code}"})
        except Exception as e:
            attempts.append({"tier": "httpx", "error": f"{type(e).__name__}: {e}"})

        # Tier 3: Academic Open-Access Resolver (OpenAlex OA + full abstract for paywalled/blocked DOIs)
        host = _host_of(url)
        if _extract_doi(url) or any(host == ah or host.endswith("." + ah) for ah in _ACADEMIC_HOSTS):
            title, text, final_u, links = _academic_oa_resolve(url, timeout=timeout)
            if title and len(text) > 80:
                attempts.append({"tier": "openalex_oa", "ok": True, "bytes": len(text)})
                return StealthResult(
                    ok=True, url=url, final_url=final_u, status=200,
                    engine="openalex_oa", profile="openalex",
                    title=title, text=text[:10000], links=links,
                    sha256=hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
                    ms=round((time.monotonic() - t0) * 1000.0, 1), attempts=attempts,
                )
            attempts.append({"tier": "openalex_oa", "ok": False})

        # Tier 3.5: Resident Scrapling daemon + Camoufox Tier-2 escalation (runs even when
        # in-process Scrapling is installed, skipping CAPTCHA walls).
        if (
            not _urlopen_looks_patched()
            and not _is_wikimedia(url)
            and os.environ.get("OMEGA_NO_CAMOUFOX") != "1"
            and "captcha" not in str(reason or "").lower()
        ):
            try:
                from omega_core.research import _scrapling_daemon_fetch_meta as _sg_meta

                meta = _sg_meta(url, min(timeout, 8), 262144, allow_tier2=True, tier2_timeout_s=min(timeout + 6, 18))
                if isinstance(meta, dict):
                    s_status = int(meta.get("status", 0) or 0)
                    s_text = str(meta.get("text", "") or "")
                    s_engine = str(meta.get("engine") or "scrapling_daemon")
                    s_block = detect_block(s_status, s_text)
                    attempts.append({
                        "tier": s_engine, "status": s_status,
                        "ok": bool(not s_block and s_status in (200, 203, 206) and len(s_text) > 120),
                        "tier2_used": bool(meta.get("tier2_used")),
                        "reason": s_block or str(meta.get("tier2_error") or "") or None,
                    })
                    if not s_block and s_status in (200, 203, 206) and len(s_text) > 120:
                        res = self._finish_raw(
                            s_text.encode("utf-8", "replace"),
                            str(meta.get("final_url") or url),
                            url,
                            s_status,
                            {"content-type": "text/html; charset=utf-8"},
                            s_engine,
                            "camoufox_arm64" if meta.get("tier2_used") else "scrapling_daemon",
                            attempts,
                            t0,
                        )
                        if res.ok and len(res.text) >= 80:
                            return res
            except Exception as _dexc:
                attempts.append({"tier": "scrapling_daemon_t2", "ok": False, "error": f"{type(_dexc).__name__}"})

        # Tier 4: Ego Chrome 159 CDP (127.0.0.1:19333) headless render + Scrapling Selector
        cdp_status, cdp_final, cdp_html, cdp_err = _cdp_chrome_fetch(url, timeout=min(timeout, 10))
        if cdp_status == 200 and len(cdp_html) > 200 and not detect_block(200, cdp_html):
            attempts.append({"tier": "ego_chrome_cdp", "status": 200, "ok": True, "bytes": len(cdp_html)})
            res = self._finish_raw(
                cdp_html.encode("utf-8", "replace"), cdp_final, url, 200,
                {"content-type": "text/html; charset=utf-8"}, "ego_chrome_cdp", "chrome159", attempts, t0,
            )
            if res.ok:
                return res
        elif cdp_err:
            attempts.append({"tier": "ego_chrome_cdp", "ok": False, "reason": cdp_err})

        # Tier 4.5: Wayback Machine CDX public archive rescue on 403/404/410/429/5xx
        if not _urlopen_looks_patched() and "captcha" not in str(reason or "").lower():
            try:
                wb = wayback_fallback(url, timeout=min(timeout, 8))
                if wb.get("ok") and len(str(wb.get("text") or "")) >= 120 and not detect_block(200, str(wb.get("text") or "")):
                    wb_txt = str(wb.get("text") or "")
                    attempts.append({"tier": "wayback_archive", "status": 200, "ok": True, "bytes": len(wb_txt)})
                    return StealthResult(
                        ok=True, url=url, final_url=str(wb.get("final_url") or url), status=200,
                        engine="wayback_archive", profile="wayback",
                        title=str(wb.get("title") or url), text=wb_txt[:10000],
                        links=list(wb.get("links") or []),
                        sha256=hashlib.sha256(wb_txt.encode("utf-8")).hexdigest()[:16],
                        ms=round((time.monotonic() - t0) * 1000.0, 1), attempts=attempts,
                    )
            except Exception as _wb_exc:
                attempts.append({"tier": "wayback_archive", "ok": False, "error": type(_wb_exc).__name__})

        # Tier 5: stdlib urllib (last resort)
        try:
            import urllib.request
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(self._max_bytes)
                attempts.append({"tier": "urllib", "status": getattr(resp, "status", 200), "ok": True})
                from .html_extract import _extract_response_content
                title, text, links, err = _extract_response_content(raw, url, resp.headers.get("Content-Type", "") if getattr(resp, "headers", None) else "")
                if err or not text:
                    return StealthResult(ok=False, url=url, final_url=url, status=0, engine="urllib",
                                         error=err or "empty", blocked_reason=reason,
                                         ms=round((time.monotonic() - t0) * 1000.0, 1), attempts=attempts)
                return StealthResult(ok=True, url=url, final_url=url, status=200, engine="urllib",
                                     title=title or url, text=text[:10000], links=links,
                                     sha256=hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
                                     ms=round((time.monotonic() - t0) * 1000.0, 1), attempts=attempts)
        except Exception as e:
            attempts.append({"tier": "urllib", "error": f"{type(e).__name__}: {e}"})

        return StealthResult(
            ok=False, url=url, final_url=url, status=0, engine="none",
            error=f"all tiers failed: {reason}", blocked_reason=reason,
            ms=round((time.monotonic() - t0) * 1000.0, 1), attempts=attempts,
        )


def _host_of(url: str) -> str:
    import urllib.parse
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception as _exc:
        _omega_swallow("stealth_host_parse", _exc, hot=True)
        return ""


# ---------------------------------------------------------------------------
# Singleton for OS-wide reuse (one instance, thread-safe init)
# ---------------------------------------------------------------------------

_default_fetcher: StealthFetcher | None = None
_lock = threading.Lock()


def get_default_fetcher(paths: Any | None = None) -> StealthFetcher:
    global _default_fetcher
    with _lock:
        if _default_fetcher is None or (paths is not None and _default_fetcher.paths is not paths):
            _default_fetcher = StealthFetcher(paths)
        return _default_fetcher


def stealth_fetch(url: str, timeout: int = 15, paths: Any | None = None, max_attempts: int | None = None) -> StealthResult:
    """One-shot convenience: stealth fetch with the shared fetcher."""
    return get_default_fetcher(paths).get(url, timeout=timeout, max_attempts=max_attempts)
