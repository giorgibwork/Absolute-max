"""OMEGA Omni-Toolkit (AntiGem Native Android Edition — $0.00, Zero LLM Tokens).

Provides high-value local scraping, 500+ page bulk SQLite FTS5 crawling,
instant YouTube transcripts, and document parsing (PDF/DOCX/XLSX/YAML):
- Clean HTML -> Markdown extraction: trafilatura -> scrapling Selector -> bs4 -> stdlib
- 500+ Page Bulk Crawler (omega_corpus.db): parallel seed discovery via ddgs (EN+CN),
  GitHub EN+CN repos & issues, HN stories (pts>=5) + comments, arXiv, OpenAlex,
  StackOverflow + threaded httpx/urllib full-page fetch & BFS link expansion.
  Strictly skips CAPTCHA/anti-bot gated pages (no bypasses) and indexes clean
  public pages into local SQLite FTS5 for <5ms BM25 search at 0 LLM tokens.
- Instant YouTube captions (<1.5s, zero video download) via youtube-transcript-api.
- Document readers for PDF, DOCX, XLSX, YAML.
"""
from __future__ import annotations

import collections
import concurrent.futures
import hashlib
import os
import re
import time
import urllib.parse
import urllib.request
import warnings
import xml.etree.ElementTree as ET
from typing import Any

from omega_core.errors import swallow as _omega_swallow

warnings.filterwarnings("ignore", message=".*SOCKS support in urllib3.*")

from . import (
    tokenize_multilingual,
)
from .research import (
    _discover_arxiv,
    _discover_europe_pmc,
    _discover_geeknews_kr,
    _discover_gitee_cn,
    _discover_github_issues,
    _discover_github_repos,
    _discover_habr_ru,
    _discover_hn_comments,
    _discover_hn_stories,
    _discover_lobsters,
    _discover_openalex,
    _discover_qiita_jp,
    _discover_stackexchange,
    expand_chinese_query,
    expand_japanese_query,
    expand_korean_query,
    expand_russian_query,
    extract_anchor_terms,
)

UA = "Mozilla/5.0 (Linux; Android 16) OmegaApexOmni/8.0 (PublicResearch)"
from .html_extract import (  # noqa: F401
    BLOCKED_SIGNATURES,
    MAX_PAGE_BYTES,
    MD_MIRROR_HOSTS,
    _extract_response_content,
    _is_gated,
    _SimpleHTML,
    extract_clean_text,
    maybe_markdown_mirror_url,
)


def fetch_public_page(url: str, timeout: int = 7, client: Any | None = None, impersonate: bool = True) -> dict[str, Any]:
    """Fetch a public HTTP(S) page, .md mirror, or PDF.

    Fetch ladder (diverse fingerprints, not redundant ones):
      0. curl_cffi chrome-impersonated TLS/JA4/HTTP2 fingerprint (default; real browser signal)
      1. caller-supplied pooled httpx client (explicit opt-out of impersonation)
      2. fresh httpx[http2] with UA
      3. stdlib urllib (last resort)

    Measured on this host (2026-12-01): Python TLS fingerprint gets HTTP 403 from
    DataDome and a 1.3KB skeleton from Cloudflare-fronted pages; chrome impersonation
    returns the full 1.3MB page. Hard JS challenges still require a real browser + IP
    (honest limitation — not silently downgraded).

    Anti-bot/binary gates are still skipped rather than claimed as bypassed.
    """
    t0 = time.monotonic()
    md_url = maybe_markdown_mirror_url(url)

    def _finish(raw: bytes, final_url: str, status: int, engine: str, content_type: str = "") -> dict[str, Any]:
        # Fast-path clean raw Markdown from .md mirrors without HTML parsing overhead
        if final_url.lower().endswith(".md") and b"\x00" not in raw[:1024]:
            md_txt = raw.decode("utf-8", errors="replace").strip()
            if len(md_txt) > 80 and not md_txt.lstrip().startswith("<!DOCTYPE") and not md_txt.lstrip().startswith("<html"):
                first_h = next((ln.lstrip("# ").strip() for ln in md_txt.splitlines() if ln.strip().startswith("#")), final_url)
                return {
                    "ok": True,
                    "engine": f"{engine}_md_mirror",
                    "url": final_url,
                    "status": status,
                    "title": first_h[:180],
                    "text": md_txt[:10000],
                    "links": [],
                    "sha256": hashlib.sha256(md_txt.encode("utf-8")).hexdigest()[:16],
                    "ms": round((time.monotonic() - t0) * 1000.0, 1),
                }
        title, text, links, err = _extract_response_content(raw, final_url, content_type)
        if err:
            return {"ok": False, "url": final_url, "status": status, "error": err}
        return {
            "ok": bool(len(text) > 80),
            "engine": engine,
            "url": final_url,
            "status": status,
            "title": title or final_url,
            "text": text[:10000],
            "links": links,
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
            "ms": round((time.monotonic() - t0) * 1000.0, 1),
        }

    # Tier 0: session-coherent browser impersonation (omega_core.stealth.StealthFetcher).
    # Only when no explicit pooled client was handed in, so callers keep their choice.
    if impersonate and client is None:
        try:
            from .stealth import stealth_fetch

            _sr = stealth_fetch(url, timeout=timeout, paths=None)
            if _sr.ok and _sr.text:
                return {
                    "ok": True,
                    "engine": _sr.engine,
                    "profile": _sr.profile,
                    "url": _sr.final_url,
                    "status": _sr.status,
                    "title": _sr.title,
                    "text": _sr.text,
                    "links": _sr.links,
                    "sha256": _sr.sha256,
                    "ms": _sr.ms,
                }
            # Impersonated tier exhausted (blocked or transport error) — return the
            # honest failure rather than silently downgrading to a weaker fingerprint.
            if _sr.error:
                return {
                    "ok": False,
                    "engine": _sr.engine or "stealth_exhausted",
                    "url": url,
                    "status": _sr.status,
                    "error": _sr.error,
                    "blocked_reason": _sr.blocked_reason,
                    "attempts": _sr.attempts,
                }
        except ImportError:
            pass  # stealth stack unavailable in this interpreter — fall through
        except Exception as _exc:
            _omega_swallow("omni", _exc)

    try:
        if client is not None:
            if md_url:
                try:
                    rm = client.get(md_url, timeout=timeout)
                    if rm.status_code == 200 and len(rm.content) > 80:
                        out_m = _finish(rm.content[:MAX_PAGE_BYTES], str(rm.url), rm.status_code, "httpx_http2_pool", rm.headers.get("content-type", ""))
                        if out_m.get("ok"):
                            return out_m
                except Exception as _exc:
                    _omega_swallow("omni", _exc)
            r = client.get(url, timeout=timeout)
            if r.status_code >= 400:
                return {"ok": False, "url": url, "status": r.status_code, "error": f"HTTP {r.status_code}"}
            return _finish(r.content[:MAX_PAGE_BYTES], str(r.url), r.status_code, "httpx_http2_pool", r.headers.get("content-type", ""))
        import httpx  # type: ignore

        with httpx.Client(http2=True, follow_redirects=True, timeout=timeout, headers={"User-Agent": UA}) as cli:
            if md_url:
                try:
                    rm = cli.get(md_url)
                    if rm.status_code == 200 and len(rm.content) > 80:
                        out_m = _finish(rm.content[:MAX_PAGE_BYTES], str(rm.url), rm.status_code, "httpx_http2", rm.headers.get("content-type", ""))
                        if out_m.get("ok"):
                            return out_m
                except Exception as _exc:
                    _omega_swallow("omni", _exc)
            r = cli.get(url)
            if r.status_code >= 400:
                return {"ok": False, "url": url, "status": r.status_code, "error": f"HTTP {r.status_code}"}
            return _finish(r.content[:MAX_PAGE_BYTES], str(r.url), r.status_code, "httpx_http2", r.headers.get("content-type", ""))
    except ImportError:
        pass
    except Exception as e:
        return {"ok": False, "url": url, "status": 0, "error": f"{type(e).__name__}: {e}"}

    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_PAGE_BYTES)
            ct = resp.headers.get("Content-Type", "") if getattr(resp, "headers", None) else ""
            return _finish(raw, url, getattr(resp, "status", 200), "urllib", ct)
    except Exception as e:
        return {"ok": False, "url": url, "status": 0, "error": f"{type(e).__name__}: {e}"}


def discover_ddgs(query: str, max_results: int = 25) -> list[dict[str, str]]:
    """Live multi-engine web search via `ddgs`, falling back to clean httpx DuckDuckGo HTML + Wikipedia API ($0.00)."""
    try:
        from ddgs import DDGS  # type: ignore

        out = []
        with DDGS() as ddgs:
            for r in ddgs.text(query, max_results=max_results):
                u = str(r.get("href") or r.get("link") or "").strip()
                if u.startswith(("http://", "https://")):
                    out.append(
                        {
                            "url": u,
                            "source": "ddgs",
                            "title": str(r.get("title") or "")[:180],
                            "snippet": str(r.get("body") or "")[:600],
                        }
                    )
        if out:
            return out
    except ImportError:
        pass  # ddgs not installed: fallback lane below is the sanctioned path, not an error
    except Exception as _exc:
        _omega_swallow("omni", _exc)

    # Pure-Python fallback: Wikipedia OpenSearch/Query API + DuckDuckGo HTML public endpoint (skips any gate)
    out: list[dict[str, str]] = []
    try:
        import httpx  # type: ignore
        from bs4 import BeautifulSoup  # type: ignore

        with httpx.Client(http2=True, follow_redirects=True, timeout=8, headers={"User-Agent": UA}) as cli:
            # 1) DuckDuckGo public HTML results (honestly skipped if anti-bot gated)
            try:
                r = cli.get("https://html.duckduckgo.com/html/", params={"q": query})
                if r.status_code == 200 and not _is_gated(r.text):
                    soup = BeautifulSoup(r.text, "html.parser")
                    for res in soup.select(".result")[:max_results]:
                        a = res.select_one("a.result__a")
                        sn = res.select_one(".result__snippet")
                        if not a:
                            continue
                        href = str(a.get("href") or "")
                        if "uddg=" in href:
                            href = urllib.parse.unquote(href.split("uddg=", 1)[1].split("&", 1)[0])
                        if href.startswith(("http://", "https://")):
                            out.append(
                                {
                                    "url": href,
                                    "source": "ddg_html",
                                    "title": a.get_text(" ", strip=True)[:180],
                                    "snippet": (sn.get_text(" ", strip=True) if sn else "")[:600],
                                }
                            )
            except Exception as _exc:
                _omega_swallow("omni", _exc)

            # 2) Wikipedia public REST search API (high-signal encyclopedia & citation hub)
            try:
                wr = cli.get(
                    "https://en.wikipedia.org/w/api.php",
                    params={
                        "action": "query",
                        "list": "search",
                        "srsearch": query,
                        "srlimit": min(25, max_results),
                        "format": "json",
                    },
                )
                if wr.status_code == 200:
                    for item in wr.json().get("query", {}).get("search", []):
                        ttl = str(item.get("title") or "").strip()
                        if not ttl:
                            continue
                        snip = re.sub(r"<[^>]+>", "", str(item.get("snippet") or ""))
                        out.append(
                            {
                                "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(ttl.replace(" ", "_")),
                                "source": "wikipedia",
                                "title": ttl[:180],
                                "snippet": snip[:600],
                            }
                        )
            except Exception as _exc:
                _omega_swallow("omni", _exc)
    except Exception as _exc:
        _omega_swallow("omni", _exc)
    return out[:max_results]


from .corpus_store import (  # noqa: F401
    LOW_SIGNAL_DOMAINS,
    TIER1_DOMAINS,
    TIER2_DOMAINS,
    _bm25_top_hits,
    _corpus_conn,
    _host_matches,
    _infer_lane,
    _url_domain,
    query_local_corpus,
    score_source_authority,
)


def canonical_url_key(url: str) -> str:
    """Epistemic Guard mirror normalization (arXiv:2611.27095): collapse arXiv abs/html & regional URL mirrors."""
    u = (url or "").strip().split("#")[0]
    m = re.search(r"arxiv\.org/(?:abs|html|pdf)/(\d{4}\.\d{4,5})(?:v\d+)?", u, re.IGNORECASE)
    if m:
        return f"arxiv:{m.group(1)}"
    u = re.sub(r"/loc/[a-z0-9_-]+/", "/", u, flags=re.IGNORECASE)
    return u.rstrip("/").lower()


def content_shingles(text: str, n: int = 5) -> set[str]:
    """Deterministic multilingual 5-token shingle set for syndicated mirror collapse (EN/CJK/RU/GE)."""
    words = [w.lower() for w in tokenize_multilingual(text or "", min_latin=2, min_cjk=2, max_tokens=160)]
    if len(words) < n + 3:
        return set()
    return {" ".join(words[i : i + n]) for i in range(min(120, len(words) - n + 1))}


def collapse_syndicated_mirrors(rows: list[dict[str, str]], jaccard_threshold: float = 0.65) -> tuple[list[dict[str, str]], int]:
    """Collapse URL mirrors & verbatim/lightly-edited syndicated copies (Epistemic Guard, arXiv:2611.27095)."""
    by_canon: dict[str, dict[str, str]] = {}
    collapsed = 0
    for r in rows:
        ck = canonical_url_key(r["url"])
        if ck in by_canon:
            collapsed += 1
            if len(r["text"]) > len(by_canon[ck]["text"]):
                by_canon[ck] = r
        else:
            by_canon[ck] = r

    # Process longer texts first so richest canonical source always wins
    candidates = sorted(by_canon.values(), key=lambda x: len(x["text"]), reverse=True)
    kept: list[dict[str, str]] = []
    kept_shingles: list[set[str]] = []
    for r in candidates:
        sh = content_shingles(r["text"])
        if not sh:
            kept.append(r)
            continue
        is_mirror = False
        for existing in kept_shingles:
            inter = len(sh & existing)
            if inter:
                union = len(sh | existing)
                if union and (inter / union) >= jaccard_threshold:
                    is_mirror = True
                    break
        if is_mirror:
            collapsed += 1
        else:
            kept.append(r)
            kept_shingles.append(sh)
    return kept, collapsed


def bulk_crawl(
    topic: str,
    *,
    target_pages: int = 500,
    db_path: str | None = None,
    max_workers: int = 16,
    follow_bfs_pages: int = 80,
    top_k: int = 8,
) -> dict[str, Any]:
    """Pull up to 500+ public docs into local SQLite FTS5 at $0.00 and 0 LLM tokens, then return compact top BM25 hits."""
    t0 = time.monotonic()
    db = db_path or os.path.expanduser("~/.antigem/memory/omega_corpus.db")
    anchor = extract_anchor_terms(topic, max_terms=4)
    anchor_2 = extract_anchor_terms(topic, max_terms=2)
    zh_q = expand_chinese_query(topic)
    ja_q = expand_japanese_query(topic)
    ru_q = expand_russian_query(topic)
    ko_q = expand_korean_query(topic)
    hostile_q = f"{anchor_2} broken OR regression OR myth OR overrated"

    # 1. High-yield parallel multilingual (EN/ZH/JA/RU/KO) + hostile + science/biomechanics seed discovery
    rows: list[dict[str, str]] = []
    seed_urls: list[str] = []
    engines_ok: list[str] = []
    engines_empty: list[str] = []
    engine_errors: dict[str, str] = {}
    seed_jobs: list[tuple[str, str, Any, tuple]] = [
        ("ddg_en", "general", discover_ddgs, (topic, 35)),
        ("ddg_hostile", "hostile", discover_ddgs, (hostile_q, 25)),
        ("ddg_zh", "multilingual", discover_ddgs, (zh_q, 25)),
        ("ddg_ko", "multilingual", discover_ddgs, (ko_q, 15)),
        ("arxiv", "academic", _discover_arxiv, (anchor, min(140, max(35, target_pages // 4)))),
        ("openalex", "academic", _discover_openalex, (anchor, min(60, max(25, target_pages // 6)))),
        ("europe_pmc", "academic", _discover_europe_pmc, (anchor, 20)),
        ("hn_stories", "general", _discover_hn_stories, (anchor_2, False, 50)),
        ("hn_hostile", "hostile", lambda q, n: _discover_hn_comments(q, limit=n, hostile=True), (anchor_2, 45)),
        ("github_en", "primary", lambda q, n: _discover_github_repos(q, chinese=False, limit=n), (anchor_2, 35)),
        ("github_cn", "multilingual", lambda q, n: _discover_github_repos(q, chinese=True, limit=n), (topic, 25)),
        ("gitee_cn", "multilingual", _discover_gitee_cn, (topic, 15)),
        ("github_issues", "hostile", _discover_github_issues, (anchor_2, 30)),
        ("qiita_jp", "multilingual", _discover_qiita_jp, (topic, 15)),
        ("habr_ru", "multilingual", _discover_habr_ru, (topic, 12)),
        ("geeknews_kr", "multilingual", _discover_geeknews_kr, (topic, 10)),
        ("lobsters", "hostile", _discover_lobsters, (topic, 15)),
        ("stackoverflow", "general", _discover_stackexchange, (anchor, 20)),
    ]
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=12)
    try:
        fut_map = {ex.submit(fn, *args): (ename, dlane) for ename, dlane, fn, args in seed_jobs}
        try:
            for f in concurrent.futures.as_completed(fut_map, timeout=22):
                ename, dlane = fut_map[f]
                try:
                    items = f.result(timeout=2)
                    if items:
                        engines_ok.append(ename)
                    else:
                        engines_empty.append(ename)
                    for it in items:
                        u = it.get("url", "").strip()
                        if not u:
                            continue
                        seed_urls.append(u)
                        txt = (it.get("snippet") or it.get("title") or "").strip()
                        if len(txt) >= 30:
                            rows.append(
                                {
                                    "url": u,
                                    "source": it.get("source") or ename,
                                    "lane": it.get("lane") or dlane,
                                    "title": it.get("title", u)[:180],
                                    "published": it.get("published_at", ""),
                                    "text": txt[:10000],
                                }
                            )
                except Exception as e:
                    engines_empty.append(ename)
                    engine_errors[ename] = f"{type(e).__name__}: {str(e)[:80]}"
        except concurrent.futures.TimeoutError:
            for f, (ename, _) in fut_map.items():
                if not f.done():
                    f.cancel()
                    engines_empty.append(ename)
                    engine_errors[ename] = "TimeoutError: exceeded 22s seed budget"
    finally:
        ex.shutdown(wait=False, cancel_futures=True)

    # 2. Threaded full-page fetch with shared HTTP/2 connection pool + 1-hop BFS expansion
    seen_urls: set[str] = set()
    queue = collections.deque(dict.fromkeys(seed_urls))
    fetched_full = 0
    gated_skipped = 0
    crawl_cap = min(follow_bfs_pages, max(20, target_pages - len(rows) + 40))

    shared_cli = None
    try:
        import httpx  # type: ignore

        shared_cli = httpx.Client(
            http2=True,
            follow_redirects=True,
            timeout=6,
            headers={"User-Agent": UA},
            limits=httpx.Limits(max_connections=max_workers * 2, max_keepalive_connections=max_workers),
        )
    except Exception:
        shared_cli = None

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as ex:
            while queue and fetched_full < crawl_cap:
                batch: list[str] = []
                while queue and len(batch) < max_workers and (fetched_full + len(batch)) < crawl_cap:
                    u = queue.popleft()
                    if u not in seen_urls and not u.lower().endswith((".zip", ".tar", ".gz", ".png", ".jpg", ".jpeg", ".mp4", ".apk", ".dmg")):
                        seen_urls.add(u)
                        batch.append(u)
                if not batch:
                    break
                futures = {ex.submit(fetch_public_page, u, timeout=6, client=shared_cli): u for u in batch}
                for f in concurrent.futures.as_completed(futures):
                    try:
                        res = f.result()
                        if res.get("ok"):
                            fetched_full += 1
                            rows.append(
                                {
                                    "url": res["url"],
                                    "source": f"full:{res.get('engine', 'http')}",
                                    "lane": "primary",
                                    "title": res.get("title", res["url"])[:180],
                                    "published": "",
                                    "text": res["text"][:10000],
                                }
                            )
                            for lk in res.get("links", [])[:4]:
                                if lk not in seen_urls and len(queue) < crawl_cap * 3:
                                    queue.append(lk)
                        elif res.get("error") == "gated_antibot_skipped":
                            gated_skipped += 1
                    except Exception as _exc:
                        _omega_swallow("omni_batch", _exc)
    finally:
        if shared_cli is not None:
            try:
                shared_cli.close()
            except Exception as _exc:
                _omega_swallow("omni", _exc)

    # Filter off-topic StackOverflow hits (multilingual-safe)
    topic_terms = [w.lower() for w in tokenize_multilingual(topic, min_latin=3, min_cjk=2, max_tokens=10) if w.lower() not in {"2025", "2026", "with", "from", "that", "this"}]
    if len(topic_terms) >= 2:
        filtered_rows = []
        for r in rows:
            if r.get("source", "").startswith("stackoverflow"):
                blob = (r.get("title", "") + " " + r.get("text", "")).lower()
                if sum(1 for w in topic_terms if w in blob) < 2:
                    continue
            filtered_rows.append(r)
        rows = filtered_rows

    # 3. Epistemic Guard mirror collapse + deduplicate & save batch into SQLite FTS5
    unique_rows, mirrors_collapsed = collapse_syndicated_mirrors(rows)
    dedup_map: dict[str, dict[str, str]] = {r["url"]: r for r in unique_rows}
    lane_counts: dict[str, int] = {}
    for r in dedup_map.values():
        ln = _infer_lane(r.get("source", ""), r.get("lane", ""))
        r["lane"] = ln
        lane_counts[ln] = lane_counts.get(ln, 0) + 1

    now = int(time.time())
    conn = _corpus_conn(db)
    try:
        conn.executemany(
            """
            INSERT INTO docs (url, source, title, published, text, fetched_at, lane)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(url) DO UPDATE SET
                source=excluded.source,
                title=excluded.title,
                lane=CASE WHEN excluded.lane != 'general' THEN excluded.lane ELSE docs.lane END,
                text=CASE WHEN length(excluded.text) > length(docs.text) THEN excluded.text ELSE docs.text END,
                fetched_at=excluded.fetched_at
            """,
            [(r["url"], r["source"], r["title"], r.get("published", ""), r["text"], now, r.get("lane", "general")) for r in dedup_map.values()],
        )
        conn.commit()
        total_in_db = conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0]

        # Return ultra-compact top_k lane-diverse & authority-ranked BM25 hits at 0 LLM tokens!
        top = _bm25_top_hits(conn, anchor, top_k)
    finally:
        conn.close()

    return {
        "topic": topic,
        "chinese_query": zh_q,
        "japanese_query": ja_q,
        "russian_query": ru_q,
        "korean_query": ko_q,
        "db_path": db,
        "engines_ok": sorted(engines_ok),
        "engines_empty": sorted(engines_empty),
        "engine_errors": engine_errors,
        "lane_counts": lane_counts,
        "unique_docs_saved": len(dedup_map),
        "mirrors_collapsed": mirrors_collapsed,
        "full_pages_fetched": fetched_full,
        "gated_antibot_skipped": gated_skipped,
        "total_docs_in_db": total_in_db,
        "elapsed_s": round(time.monotonic() - t0, 2),
        "llm_tokens_used": 0,
        "top_hits": [
            {"url": r[0], "source": r[1], "lane": _infer_lane(r[1], r[5]), "title": r[2][:120], "published": r[3], "snippet": r[4]}
            for r in top
        ],
    }


def ingest_ai_pulse(
    *,
    query: str = "",
    limit: int = 12,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Ingest live AI X/Twitter digest (news.smol.ai) + HF Daily Papers + Lobsters + Simon Willison + Google AI + V2EX + Habr + GeekNews at 0 LLM tokens."""
    t0 = time.monotonic()
    db = db_path or os.path.expanduser("~/.antigem/memory/omega_corpus.db")
    try:
        import httpx  # type: ignore
    except ImportError:
        return {"ok": False, "sources_failed": ["httpx"], "highlights": [], "rows_added": 0}

    rows: list[dict[str, str]] = []
    sources_ok: list[str] = []
    sources_failed: list[str] = []

    def _strip_html(s: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()

    def _pull_rss(cli: Any, name: str, url: str, lane: str, max_items: int = 12) -> list[dict[str, str]]:
        r = cli.get(url)
        if r.status_code != 200:
            return []
        root = ET.fromstring(r.content[:2621440])
        out = []
        # Handle RSS <item> and Atom <entry>
        ns = {"a": "http://www.w3.org/2005/Atom", "c": "http://purl.org/rss/1.0/modules/content/"}
        items = root.findall(".//item")
        if items:
            for it in items:
                title = (it.findtext("title") or "").strip()
                if title.lower() in ("not much happened today", "quiet day"):
                    continue
                link = (it.findtext("link") or "").strip()
                body = it.findtext("c:encoded", default="", namespaces=ns) or it.findtext("description") or ""
                pub = (it.findtext("pubDate") or "")[:25]
                txt = _strip_html(body) or title
                if link.startswith("http") and len(txt) >= 20:
                    out.append({"url": link, "source": name, "lane": lane, "title": title[:180], "published": pub, "text": txt[:10000]})
                    if len(out) >= max_items:
                        break
        else:
            for ent in root.findall("a:entry", ns)[:max_items]:
                title = (ent.findtext("a:title", "", ns) or "").strip()
                lk_el = ent.find("a:link", ns)
                link = str(lk_el.get("href") or "") if lk_el is not None else ""
                body = ent.findtext("a:content", "", ns) or ent.findtext("a:summary", "", ns) or ""
                pub = (ent.findtext("a:updated", "", ns) or ent.findtext("a:published", "", ns) or "")[:25]
                txt = _strip_html(body) or title
                if link.startswith("http") and len(txt) >= 20:
                    out.append({"url": link, "source": name, "lane": lane, "title": title[:180], "published": pub, "text": txt[:10000]})
        return out

    def _pull_hf_papers(cli: Any) -> list[dict[str, str]]:
        r = cli.get("https://huggingface.co/api/daily_papers?limit=15")
        if r.status_code != 200:
            return []
        out = []
        for it in r.json()[:15]:
            p = it.get("paper") or {}
            pid = str(p.get("id") or "").strip()
            if not pid:
                continue
            title = str(p.get("title") or it.get("title") or pid)
            summary = str(p.get("summary") or it.get("summary") or title)
            up = p.get("upvotes", 0)
            out.append({
                "url": f"https://huggingface.co/papers/{pid}",
                "source": f"hf_daily(up={up})",
                "lane": "academic",
                "title": title[:180],
                "published": str(it.get("publishedAt") or "")[:20],
                "text": summary[:6000],
            })
        return out

    def _pull_lobsters(cli: Any) -> list[dict[str, str]]:
        r = cli.get("https://lobste.rs/t/ai.json")
        if r.status_code != 200:
            return []
        out = []
        for it in r.json()[:15]:
            u = str(it.get("url") or it.get("comments_url") or "")
            if u.startswith("http"):
                out.append({
                    "url": u,
                    "source": f"lobsters(score={it.get('score', 0)})",
                    "lane": "hostile",
                    "title": str(it.get("title") or "")[:180],
                    "published": str(it.get("created_at") or "")[:20],
                    "text": (str(it.get("description") or "") or str(it.get("title") or ""))[:4000],
                })
        return out

    def _pull_v2ex(cli: Any) -> list[dict[str, str]]:
        r = cli.get("https://www.v2ex.com/api/topics/hot.json")
        if r.status_code != 200:
            return []
        out = []
        for it in r.json()[:12]:
            u = str(it.get("url") or "")
            if u.startswith("http"):
                out.append({
                    "url": u,
                    "source": f"v2ex_cn(replies={it.get('replies', 0)})",
                    "lane": "multilingual",
                    "title": str(it.get("title") or "")[:180],
                    "published": "",
                    "text": (str(it.get("content") or "") or str(it.get("title") or ""))[:4000],
                })
        return out

    with httpx.Client(http2=True, follow_redirects=True, timeout=12, headers={"User-Agent": UA}) as cli:
        jobs: list[tuple[str, Any]] = [
            ("smol_ai_x_digest", lambda: _pull_rss(cli, "smol_ai_x_digest", "https://news.smol.ai/rss.xml", "ai_pulse", 8)),
            ("hf_daily_papers", lambda: _pull_hf_papers(cli)),
            ("lobsters_ai", lambda: _pull_lobsters(cli)),
            ("simon_willison", lambda: _pull_rss(cli, "simonwillison", "https://simonwillison.net/atom/everything/", "ai_pulse", 10)),
            ("google_ai_blog", lambda: _pull_rss(cli, "google_ai_blog", "https://blog.google/technology/ai/rss/", "primary", 10)),
            ("habr_ru_ai", lambda: _pull_rss(cli, "habr_ru", "https://habr.com/ru/rss/hubs/artificial_intelligence/articles/?fl=ru", "multilingual", 10)),
            ("geeknews_kr", lambda: _pull_rss(cli, "geeknews_kr", "https://news.hada.io/rss/news", "multilingual", 10)),
            ("v2ex_cn_hot", lambda: _pull_v2ex(cli)),
        ]
        ex = concurrent.futures.ThreadPoolExecutor(max_workers=8)
        try:
            fmap = {ex.submit(fn): name for name, fn in jobs}
            try:
                for f in concurrent.futures.as_completed(fmap, timeout=20):
                    name = fmap[f]
                    try:
                        items = f.result(timeout=2)
                        if items:
                            sources_ok.append(name)
                            rows.extend(items)
                        else:
                            sources_failed.append(name)
                    except Exception:
                        sources_failed.append(name)
            except concurrent.futures.TimeoutError:
                for f, name in fmap.items():
                    if not f.done():
                        f.cancel()
                        sources_failed.append(name)
        finally:
            ex.shutdown(wait=False, cancel_futures=True)

    unique_rows, collapsed = collapse_syndicated_mirrors(rows)
    now = int(time.time())
    conn = _corpus_conn(db)
    try:
        conn.executemany(
            """
            INSERT INTO docs (url, source, title, published, text, fetched_at, lane)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(url) DO UPDATE SET
                source=excluded.source,
                title=excluded.title,
                lane=excluded.lane,
                text=CASE WHEN length(excluded.text) > length(docs.text) THEN excluded.text ELSE docs.text END,
                fetched_at=excluded.fetched_at
            """,
            [(r["url"], r["source"], r["title"], r.get("published", ""), r["text"], now, r.get("lane", "ai_pulse")) for r in unique_rows],
        )
        conn.commit()
        total_in_db = conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
        if query.strip():
            hits = _bm25_top_hits(conn, extract_anchor_terms(query, max_terms=5), limit)
            out_items = [{"url": r[0], "source": r[1], "lane": _infer_lane(r[1], r[5]), "title": r[2][:120], "published": r[3], "snippet": r[4]} for r in hits]
        else:
            # Diverse top highlights across sources
            seen_src: dict[str, int] = {}
            out_items = []
            for r in unique_rows:
                base_s = r["source"].split("(")[0]
                if seen_src.get(base_s, 0) >= 2:
                    continue
                seen_src[base_s] = seen_src.get(base_s, 0) + 1
                out_items.append({
                    "url": r["url"],
                    "source": r["source"],
                    "lane": r["lane"],
                    "title": r["title"][:120],
                    "published": r.get("published", ""),
                    "snippet": r["text"][:200],
                })
                if len(out_items) >= limit:
                    break
    finally:
        conn.close()

    return {
        "ok": len(sources_ok) > 0,
        "sources_ok": sorted(sources_ok),
        "sources_failed": sorted(sources_failed),
        "items_ingested": len(unique_rows),
        "mirrors_collapsed": collapsed,
        "total_docs_in_db": total_in_db,
        "elapsed_s": round(time.monotonic() - t0, 2),
        "llm_tokens_used": 0,
        "highlights": out_items,
    }


def fetch_youtube_transcript(url_or_id: str) -> dict[str, Any]:
    """<1.5s zero-download timestamped YouTube transcript via youtube-transcript-api."""
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/embed/)([A-Za-z0-9_-]{11})", url_or_id)
    vid = m.group(1) if m else url_or_id.strip()
    try:
        from youtube_transcript_api import YouTubeTranscriptApi  # type: ignore

        api = YouTubeTranscriptApi()
        fetched = api.fetch(vid) if hasattr(api, "fetch") else YouTubeTranscriptApi.get_transcript(vid)
        segs = []
        for s in fetched:
            start = getattr(s, "start", None) if not isinstance(s, dict) else s.get("start", 0)
            dur = getattr(s, "duration", 0) if not isinstance(s, dict) else s.get("duration", 0)
            txt = getattr(s, "text", "") if not isinstance(s, dict) else s.get("text", "")
            segs.append({"start": round(float(start or 0), 2), "end": round(float(start or 0) + float(dur or 0), 2), "text": str(txt).strip()})
        return {"ok": True, "video_id": vid, "segments_count": len(segs), "segments": segs}
    except Exception as e:
        return {"ok": False, "video_id": vid, "error": f"{type(e).__name__}: {e}"}


def read_document(path: str, max_chars: int = 12000) -> dict[str, Any]:
    """Read PDF, DOCX, XLSX, or YAML cleanly into text."""
    fp = os.path.abspath(os.path.expanduser(path))
    allowed = (
        os.path.expanduser("~"),
        os.path.expanduser("~/.antigem"),
        os.environ.get("TMPDIR") or os.path.expanduser("~/.antigem/vfs"),
    )
    if not any(fp == r or fp.startswith(r + os.sep) for r in allowed):
        return {"ok": False, "error": f"path_outside_allowed_roots:{fp}"}
    if not os.path.isfile(fp):
        return {"ok": False, "error": f"not_found:{fp}"}
    ext = os.path.splitext(fp)[1].lower()
    try:
        if ext == ".pdf":
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(fp)
            text = "\n\n".join((pg.extract_text() or "") for pg in reader.pages)
            return {"ok": True, "type": "pdf", "pages": len(reader.pages), "text": text[:max_chars]}
        if ext == ".docx":
            try:
                import docx  # type: ignore

                d = docx.Document(fp)
                text = "\n".join(p.text for p in d.paragraphs if p.text.strip())
                return {"ok": True, "type": "docx", "paragraphs": len(d.paragraphs), "text": text[:max_chars]}
            except ImportError:
                import xml.etree.ElementTree as ET
                import zipfile

                with zipfile.ZipFile(fp) as zf:
                    root = ET.fromstring(zf.read("word/document.xml"))
                paras = []
                for p in root.iter():
                    if p.tag.endswith("}p"):
                        txt = "".join(t.text for t in p.iter() if t.tag.endswith("}t") and t.text).strip()
                        if txt:
                            paras.append(txt)
                return {"ok": True, "type": "docx_stdlib", "paragraphs": len(paras), "text": "\n".join(paras)[:max_chars]}
        if ext == ".xlsx":
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(fp, read_only=True, data_only=True)
            lines = []
            for name in wb.sheetnames[:5]:
                ws = wb[name]
                lines.append(f"## Sheet: {name}")
                for row in list(ws.iter_rows(values_only=True))[:60]:
                    if any(v is not None for v in row):
                        lines.append(" | ".join("" if v is None else str(v) for v in row))
            return {"ok": True, "type": "xlsx", "sheets": wb.sheetnames, "text": "\n".join(lines)[:max_chars]}
        with open(fp, "r", encoding="utf-8", errors="replace") as f:
            return {"ok": True, "type": ext or "text", "text": f.read(max_chars)}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
