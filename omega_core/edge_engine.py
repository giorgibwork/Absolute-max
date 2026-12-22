"""Non-consensus discovery, evidence scoring, and deterministic execution gating."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

_MAX_BODY_BYTES = 196608
_NUMBER_RX = re.compile(
    r"(?<![\w.])\d+(?:[.,]\d+)?\s*(?:%|ms|sec(?:onds?)?|s|Hz|kHz|MHz|GB|MB|KB|requests?/s|req/s|мс)(?!\w)",
    re.IGNORECASE,
)
_MECHANISM_RX = re.compile(
    r"(?:\b(?:because|caus(?:e|es|ed|ing)|reduces?|increases?|improves?|degrades?|prevents?|avoids?|leads?\s+to|results?\s+in|due\s+to|versus|vs\.?)\b|因为|导致|减少|提高|降低|然而|相反|потому|уменьшает|увеличивает|улучшает|однако)",
    re.IGNORECASE,
)
_CONTRADICTION_RX = re.compile(
    r"(?:\b(?:but|however|contrary|contradict\w*|instead|limitation|failure|regression|nevertheless)\b|但|然而|相反|но|однако|против)",
    re.IGNORECASE,
)
_GENERIC_RX = re.compile(
    r"(?:\b(?:best|tips|guide|tutorial|top\s+10|best\s+practices|lifehack|everyone)\b|最佳|技巧|教程|лучшие|советы|руководство)",
    re.IGNORECASE,
)
_CJK_RX = re.compile(r"[\u4e00-\u9fff]")
_CYRILLIC_RX = re.compile(r"[\u0400-\u04ff]")
_EXTRA_SEO_DOMAINS = frozenset({
    "dev.to",
    "linkedin.com",
    "hackernoon.com",
    "analyticsvidhya.com",
    "medium.com",
    "towardsdatascience.com",
})
_PAPER_DOMAINS = frozenset({
    "arxiv.org",
    "doi.org",
    "openalex.org",
    "pubmed.ncbi.nlm.nih.gov",
    "europepmc.org",
    "semanticscholar.org",
    "cyberleninka.ru",
})
_CN_RU_DOMAINS = frozenset({
    "v2ex.com",
    "juejin.cn",
    "zhihu.com",
    "habr.com",
    "csdn.net",
    "gitee.com",
    "cnblogs.com",
    "bilibili.com",
})
_NICHE_DOMAINS = frozenset({
    "news.ycombinator.com",
    "lobste.rs",
    "reddit.com",
    "stackoverflow.com",
    "qiita.com",
})
_PRIMARY_SOURCE_RX = re.compile(r"(?:github|gitlab|arxiv|doi|openalex|pubmed|europepmc|habr|v2ex|juejin|cyberleninka|lobste|reddit|stackoverflow)", re.IGNORECASE)


def _host(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower().removeprefix("www.")
    except Exception:
        return ""


def _language(text: str) -> str:
    if _CJK_RX.search(text or ""):
        return "zh"
    if _CYRILLIC_RX.search(text or ""):
        return "ru"
    return "en"


def _is_seo(item: dict[str, Any]) -> bool:
    host = _host(str(item.get("url") or ""))
    if host in _EXTRA_SEO_DOMAINS:
        return True
    try:
        from .tx_gate import SEO_BLOG_DOMAINS
    except Exception:
        SEO_BLOG_DOMAINS = frozenset()
    if host in SEO_BLOG_DOMAINS:
        return True
    title = str(item.get("title") or "")
    source = str(item.get("source") or "")
    return bool(_GENERIC_RX.search(title) and not _PRIMARY_SOURCE_RX.search(f"{source} {item.get('url') or ''}"))


def _classify_source(item: dict[str, Any]) -> str:
    if _is_seo(item):
        return "seo"
    source = str(item.get("source") or "").lower()
    url = str(item.get("url") or "").lower()
    blob = f"{source} {url}"
    if "github" in blob and any(word in blob for word in ("issue", "commit", "changelog", "release")):
        return "github_primary"
    if "primary" in source or "user_explicit" in source:
        return "papers_primary"
    if any(domain in blob for domain in _PAPER_DOMAINS):
        return "papers_primary"
    if any(domain in blob for domain in _CN_RU_DOMAINS) or _language(str(item.get("text") or item.get("snippet") or "")) != "en":
        return "cn_ru_practitioner"
    if any(domain in blob for domain in _NICHE_DOMAINS) or any(word in blob for word in ("hacker", "lobsters", "reddit")):
        return "niche_feed"
    return str(item.get("lane") or "other")


def _unique(values: list[str], limit: int) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))[:limit]


def extract_evidence(text: str) -> dict[str, list[str]]:
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+|\n+", text or "") if len(part.strip()) >= 20]
    numbers: list[str] = []
    mechanisms: list[str] = []
    contradictions: list[str] = []
    for sentence in sentences:
        found = [match.group(0) for match in _NUMBER_RX.finditer(sentence)]
        numbers.extend(found)
        if _MECHANISM_RX.search(sentence) and (found or len(sentence) >= 60):
            mechanisms.append(sentence[:500])
        if _CONTRADICTION_RX.search(sentence) and (found or len(sentence) >= 60):
            contradictions.append(sentence[:500])
    return {
        "numbers": _unique(numbers, 12),
        "mechanisms": _unique(mechanisms, 6),
        "contradictions": _unique(contradictions, 6),
    }


def score_finding(finding: dict[str, Any], question: str = "") -> float:
    lane = str(finding.get("edge_lane") or _classify_source(finding))
    evidence = finding.get("evidence") or extract_evidence(str(finding.get("text") or finding.get("snippet") or ""))
    score = 18.0
    score += {
        "github_primary": 30.0,
        "papers_primary": 28.0,
        "cn_ru_practitioner": 22.0,
        "niche_feed": 16.0,
        "hostile_issues": 20.0,
        "other": 5.0,
        "seo": -45.0,
    }.get(lane, 5.0)
    language = str(finding.get("language") or _language(str(finding.get("text") or "")))
    if language in ("zh", "ru"):
        score += 12.0
    score += min(18.0, len(evidence.get("numbers") or []) * 6.0)
    score += min(18.0, len(evidence.get("mechanisms") or []) * 6.0)
    score += min(12.0, len(evidence.get("contradictions") or []) * 6.0)
    query_tokens = {token for token in re.findall(r"[\w+-]+", question.lower()) if len(token) >= 3}
    blob = f"{finding.get('title', '')} {finding.get('snippet', '')} {finding.get('text', '')}".lower()
    overlap = len(query_tokens & set(re.findall(r"[\w+-]+", blob)))
    score += min(12.0, overlap * 3.0)
    if _GENERIC_RX.search(str(finding.get("title") or "")) and lane in ("other", "seo"):
        score -= 18.0
    if finding.get("fetch_ok") is False:
        score -= 8.0
    return round(max(0.0, min(100.0, score)), 2)


def _response_record(url: str, status: int, raw: bytes, content_type: str, engine: str, error: str = "") -> dict[str, Any]:
    from .html_extract import _extract_response_content
    from .omni_fetch import detect_block

    title, text, links, parse_error = _extract_response_content(raw, url, content_type)
    blocked = detect_block(status, text) or parse_error or error
    ok = status in (200, 203, 206) and len(text) >= 80 and not blocked
    return {
        "ok": ok,
        "url": url,
        "final_url": url,
        "status": status,
        "engine": engine,
        "title": title,
        "text": text[:12000],
        "links": links,
        "error": "" if ok else (blocked or "empty_or_thin_response"),
        "blocked_reason": blocked,
    }


def _direct_fetch(url: str, timeout: int) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": "OmegaEdgeEngine/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(_MAX_BODY_BYTES)
            return _response_record(
                url,
                int(getattr(response, "status", 200) or 200),
                raw,
                response.headers.get("Content-Type", ""),
                "urllib",
            )
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(_MAX_BODY_BYTES)
            content_type = exc.headers.get("Content-Type", "") if exc.headers else ""
        except Exception:
            raw, content_type = b"", ""
        return _response_record(url, int(exc.code), raw, content_type, "urllib", f"http_{exc.code}")
    except Exception as exc:
        return {
            "ok": False,
            "url": url,
            "final_url": url,
            "status": 0,
            "engine": "urllib",
            "title": "",
            "text": "",
            "error": f"{type(exc).__name__}: {exc}"[:240],
            "blocked_reason": type(exc).__name__,
        }


def fetch_with_stealth_escalation(url: str, *, timeout: int = 8, paths: Any = None) -> dict[str, Any]:
    direct = _direct_fetch(url, max(2, int(timeout)))
    attempts = [{"tier": "urllib", "status": direct.get("status"), "blocked": direct.get("blocked_reason") or None}]
    if direct.get("ok"):
        direct["attempts"] = attempts
        return direct
    try:
        from .omni_fetch import get_default_fetcher

        result = get_default_fetcher(paths).get(url, timeout=max(2, int(timeout)), max_attempts=3)
        record = result.to_dict()
        record["final_url"] = result.final_url
        record["attempts"] = attempts + list(result.attempts or [])
        record["stealth_escalated"] = True
        if record.get("ok"):
            return record
    except Exception as exc:
        record = {
            "ok": False,
            "url": url,
            "final_url": url,
            "status": 0,
            "engine": "none",
            "title": "",
            "text": "",
            "error": f"{type(exc).__name__}: {exc}"[:240],
            "attempts": attempts,
            "stealth_escalated": True,
        }
    try:
        from .research import _scrapling_get

        status, body = _scrapling_get(url, timeout=max(2, int(timeout)), max_bytes=_MAX_BODY_BYTES)
        if status == 200 and body:
            rescued = _response_record(url, status, body.encode("utf-8", "replace"), "text/html", "scrapling_bridge")
            if rescued.get("ok"):
                rescued["attempts"] = record.get("attempts", attempts) + [{"tier": "scrapling_bridge", "status": status, "ok": True}]
                rescued["stealth_escalated"] = True
                return rescued
            record["stealth_rescue"] = rescued.get("error")
        else:
            record["stealth_rescue"] = f"http_{status}" if status else "transport_error"
    except Exception as exc:
        record["stealth_rescue"] = f"{type(exc).__name__}: {exc}"[:240]
    record["attempts"] = record.get("attempts", attempts)
    record["stealth_escalated"] = True
    return record


def _github_gh_json(url: str) -> dict[str, Any] | None:
    try:
        import shutil
        import subprocess

        if not shutil.which("gh"):
            return None
        proc = subprocess.run(["gh", "api", url], capture_output=True, text=True, timeout=12)
        if proc.returncode == 0:
            return json.loads(proc.stdout)
    except Exception:
        return None
    return None


def _github_scrapling_json(url: str) -> dict[str, Any] | None:
    try:
        from .research import _scrapling_get

        status, body = _scrapling_get(url, timeout=7, max_bytes=_MAX_BODY_BYTES)
        if status == 200 and body:
            return json.loads(body)
    except Exception:
        return None
    return None


def _github_fallback_json(url: str) -> dict[str, Any] | None:
    data = _github_gh_json(url)
    if data is not None:
        return data
    return _github_scrapling_json(url)


def _github_json(url: str) -> dict[str, Any] | None:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "OmegaEdgeEngine/1.0"}
    token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=7) as response:
            return json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code not in (403, 429):
            return None
    except Exception:
        return _github_fallback_json(url)
    return _github_fallback_json(url)


def _discover_github_primary(query: str, limit: int = 3) -> list[dict[str, Any]]:
    encoded = urllib.parse.quote(query)
    endpoints = (
        ("github_issues", "search/issues", encoded),
        ("github_commits", "search/commits", encoded),
        ("github_changelogs", "search/repositories", urllib.parse.quote(f"{query} changelog")),
    )
    hits: list[dict[str, Any]] = []
    for source, endpoint, q in endpoints:
        data = _github_json(f"https://api.github.com/{endpoint}?q={q}&per_page={limit}")
        if not isinstance(data, dict):
            continue
        for item in (data.get("items") or [])[:limit]:
            if not isinstance(item, dict):
                continue
            url = str(item.get("html_url") or "")
            if not url:
                continue
            if source == "github_commits":
                commit = item.get("commit") or {}
                message = str(commit.get("message") or item.get("message") or "")
                title = message.splitlines()[0] if message else url
                snippet = message
                published = str((commit.get("author") or {}).get("date") or item.get("created_at") or "")
            elif source == "github_changelogs":
                title = f"{item.get('full_name') or item.get('name') or url} releases/changelog"
                snippet = str(item.get("description") or "")
                published = str(item.get("updated_at") or "")
            else:
                title = str(item.get("title") or url)
                snippet = str(item.get("body") or item.get("title") or "")
                published = str(item.get("created_at") or "")
            hits.append({
                "url": url,
                "title": title[:240],
                "snippet": snippet[:4000],
                "source": source,
                "lane": "primary_code",
                "published_at": published,
            })
    return hits


def discover_non_consensus(question: str, *, budget_s: float = 8.0) -> tuple[list[dict[str, Any]], list[str]]:
    from . import research

    query = str(question or "").strip()
    if not query:
        return [], []
    try:
        discovered, indexes = research.live_discover_multi_index(
            query,
            date_sensitive=research.is_date_sensitive(query),
            deep_indexes=True,
            budget_s=max(2.0, float(budget_s) * 0.65),
        )
    except Exception:
        discovered, indexes = [], []
    zh_query = research.native_chinese_query(query)
    ru_query = research.native_russian_query(query)
    jobs: list[tuple[str, Any]] = [
        ("github_primary", lambda: _discover_github_primary(query)),
        ("papers_primary", lambda: research._discover_arxiv(query, limit=3)),
        ("niche_feed", lambda: research._discover_lobsters(query, limit=3)),
    ]
    if zh_query and zh_query != query:
        jobs.extend([
            ("cn_practitioner", lambda: research._discover_v2ex_cn(zh_query, limit=3)),
            ("cn_technical", lambda: research._discover_juejin_cn(zh_query, limit=3)),
        ])
    if ru_query and ru_query != query:
        jobs.extend([
            ("ru_practitioner", lambda: research._discover_habr_ru(ru_query, limit=3)),
            ("ru_papers", lambda: research._discover_cyberleninka_ru(ru_query, limit=3)),
        ])
    import queue

    output: queue.Queue[tuple[str, list[dict[str, Any]] | None, str]] = queue.Queue()

    def worker(name: str, fn: Any) -> None:
        try:
            result = fn()
            output.put((name, result if isinstance(result, list) else None, ""))
        except Exception as exc:
            output.put((name, None, f"{type(exc).__name__}: {exc}"[:160]))

    for name, fn in jobs:
        threading.Thread(target=worker, args=(name, fn), daemon=True).start()
    deadline = time.monotonic() + max(4.0, float(budget_s) * 0.5)
    completed: set[str] = set()

    def consume(name: str, result: list[dict[str, Any]] | None) -> None:
        if name in completed:
            return
        completed.add(name)
        if result:
            discovered.extend(result)
            indexes.append(name)

    while len(completed) < len(jobs):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            name, result, _error = output.get(timeout=min(0.25, remaining))
        except queue.Empty:
            continue
        consume(name, result)
    while True:
        try:
            name, result, _error = output.get_nowait()
        except queue.Empty:
            break
        consume(name, result)
    return _dedupe(discovered), sorted(set(indexes))


def _dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip().rstrip("/")
        if not url or url in seen:
            continue
        seen.add(url)
        result.append(dict(item))
    return result


def _bayesian_findings(findings: list[dict[str, Any]], question: str, paths: Any) -> dict[str, Any]:
    from .bayesian_engine import bayesian_update

    hypotheses = [
        {"id": "H_yes", "statement": question, "prior": 0.5},
        {"id": "H_no", "statement": f"Not: {question}", "prior": 0.5},
    ]
    evidence: list[dict[str, Any]] = []
    for finding in findings:
        probability = max(0.02, min(0.98, 0.5 + float(finding.get("asymmetry_score") or 0.0) / 200.0))
        evidence.append({
            "text": f"{finding.get('title', '')} {finding.get('snippet', '')}".strip(),
            "likelihoods": {"H_yes": probability, "H_no": round(1.0 - probability, 4)},
        })
    return bayesian_update(
        hypotheses,
        evidence,
        use_decision1=False,
        damping=0.75,
        topic=question,
        paths=paths,
        record=False,
    )


def run_edge_engine(
    question: str,
    *,
    constraints: dict[str, Any] | None = None,
    paths: Any = None,
    max_sources: int = 12,
    discovery_budget_s: float = 8.0,
    fetch_bodies: bool = True,
    fetch_timeout: int = 6,
    discovery: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    from . import get_paths
    from .tx_gate import audit_research_lanes, filter_candidates_deterministic

    started = time.monotonic()
    p = paths or get_paths()
    research_plan: dict[str, Any] = {}
    try:
        from .research_institution import plan_research_problem

        full_plan = plan_research_problem(question)
        research_plan = {
            "domain": full_plan.get("domain", "general"),
            "decision_pivotal_questions": full_plan.get("decision_pivotal_questions") or [],
            "conventional_baseline_to_beat": full_plan.get("conventional_baseline_to_beat") or "",
            "specialist_queries": full_plan.get("specialist_queries") or {},
            "investigator_roles": full_plan.get("investigator_roles") or [],
        }
    except Exception as exc:
        research_plan = {
            "domain": "general",
            "decision_pivotal_questions": [],
            "conventional_baseline_to_beat": "",
            "specialist_queries": {},
            "error": f"{type(exc).__name__}: {exc}"[:160],
        }
    if discovery is None:
        found, indexes = discover_non_consensus(question, budget_s=discovery_budget_s)
    else:
        found, indexes = _dedupe(discovery), ["provided"]
    findings: list[dict[str, Any]] = []
    dropped_seo_items: list[dict[str, Any]] = []
    fetch_records: list[dict[str, Any]] = []
    noise_dropped = 0
    for item in _dedupe(found)[: max(0, min(50, int(max_sources)))]:
        if _is_seo(item):
            noise_dropped += 1
            seo_copy = dict(item)
            seo_copy["text"] = str(item.get("text") or item.get("snippet") or "")[:12000]
            seo_copy["edge_lane"] = "seo"
            dropped_seo_items.append(seo_copy)
            continue
        url = str(item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        if fetch_bodies:
            fetched = fetch_with_stealth_escalation(url, timeout=fetch_timeout, paths=p)
        else:
            fetched = {"ok": False, "text": "", "engine": "not_requested", "attempts": []}
        fetch_records.append({
            "url": url,
            "ok": bool(fetched.get("ok")),
            "engine": str(fetched.get("engine") or ""),
            "status": fetched.get("status"),
            "stealth_escalated": bool(fetched.get("stealth_escalated")),
            "attempts": (fetched.get("attempts") or [])[:12],
        })
        text = str(fetched.get("text") or item.get("snippet") or item.get("text") or "")
        if not text and fetched.get("blocked_reason"):
            continue
        evidence = extract_evidence(text)
        combined = dict(item)
        combined["text"] = text[:12000]
        combined["fetch_ok"] = bool(fetched.get("ok"))
        combined["fetch_engine"] = str(fetched.get("engine") or "")
        combined["evidence"] = evidence
        combined["edge_lane"] = _classify_source(combined)
        combined["language"] = _language(text or str(item.get("title") or ""))
        combined["asymmetry_score"] = score_finding(combined, question)
        findings.append(combined)

    lineage_pool = findings + dropped_seo_items
    lineage_summary = {
        "total_documents": len(lineage_pool),
        "independent_lines_count": len(lineage_pool),
        "syndicated_duplicates_collapsed": 0,
    }
    try:
        from .research_institution import deduplicate_evidence_lineage

        dedup_res = deduplicate_evidence_lineage(lineage_pool)
        lineage_summary = {
            "total_documents": int(dedup_res.get("total_documents", len(lineage_pool))),
            "independent_lines_count": int(dedup_res.get("independent_lines_count", len(lineage_pool))),
            "syndicated_duplicates_collapsed": int(dedup_res.get("syndicated_duplicates_collapsed", 0)),
        }
        n_findings = len(findings)
        for cluster in dedup_res.get("clusters") or []:
            member_indices = [int(i) for i in (cluster.get("member_indices") or []) if 0 <= int(i) < n_findings]
            if not member_indices:
                continue
            cluster_size = int(cluster.get("member_count") or len(member_indices))
            canonical_url = str(cluster.get("canonical_url") or "")
            canonical_idx = next(
                (i for i in member_indices if str(findings[i].get("url") or "") == canonical_url),
                member_indices[0],
            )
            cluster_score = float(cluster.get("lineage_score") or 0.0)
            for i in member_indices:
                is_canonical = i == canonical_idx
                findings[i]["lineage_cluster_id"] = str(cluster.get("cluster_id") or "")
                findings[i]["lineage_cluster_size"] = cluster_size
                findings[i]["is_canonical_lineage"] = is_canonical
                findings[i]["lineage_score"] = cluster_score
                if not is_canonical:
                    raw_asym = float(findings[i].get("asymmetry_score") or 0.0)
                    penalty = min(40.0, 18.0 + 2.0 * max(0, cluster_size - 2))
                    findings[i]["raw_asymmetry_score"] = raw_asym
                    findings[i]["asymmetry_score"] = round(max(0.0, raw_asym - penalty), 2)
    except Exception:
        for f_item in findings:
            f_item.setdefault("lineage_cluster_size", 1)
            f_item.setdefault("is_canonical_lineage", True)

    lane_audit = audit_research_lanes(findings, preserve_primary=True)
    survivors = lane_audit.get("survivors") or []
    bayesian = _bayesian_findings(survivors, question, p)
    posteriors = bayesian.get("posteriors") or bayesian.get("posterior") or {}
    confidence = float(posteriors.get("H_yes") or 0.0)
    plays: list[dict[str, Any]] = []
    ordered = sorted(
        survivors,
        key=lambda item: (
            1 if item.get("is_canonical_lineage", True) else 0,
            float(item.get("asymmetry_score") or 0.0),
            float(item.get("lineage_score") or 0.0),
        ),
        reverse=True,
    )
    for rank, finding in enumerate(ordered, 1):
        evidence = finding.get("evidence") or {}
        mechanism = (evidence.get("mechanisms") or [finding.get("snippet") or finding.get("text") or ""])[0]
        url = str(finding.get("url") or "")
        play = {
            "id": f"edge-{rank}",
            "title": str(finding.get("title") or url)[:240],
            "description": str(mechanism)[:500],
            "summary": str(mechanism)[:500],
            "text": f"{finding.get('title', '')} {mechanism} {url}"[:2000],
            "workspace_path": str(p.repo_root),
            "action": "verify",
            "next_step": f"Reproduce the measured mechanism from {url}",
            "evidence_urls": [url],
            "verification_url": str(finding.get("verification_url") or url),
            "asymmetry_score": finding.get("asymmetry_score"),
            "bayesian_confidence": round(confidence, 6),
            "fetch_ok": finding.get("fetch_ok"),
            "edge_lane": finding.get("edge_lane"),
            "is_canonical_lineage": finding.get("is_canonical_lineage", True),
            "lineage_cluster_size": finding.get("lineage_cluster_size", 1),
            "lineage_score": finding.get("lineage_score"),
            "evidence": evidence,
        }
        plays.append(play)
    filtered = filter_candidates_deterministic(plays, constraints or {})
    for play in filtered["allowed"] + filtered["blocked"]:
        evidence = play.get("evidence") or {}
        play["execution_ready"] = bool(
            play["_gate"]["ok"]
            and play.get("fetch_ok")
            and play.get("is_canonical_lineage", True)
            and float(play.get("asymmetry_score") or 0.0) >= 45.0
            and (evidence.get("mechanisms") or evidence.get("numbers"))
        )
    ready = [play for play in filtered["allowed"] if play.get("execution_ready")]
    return {
        "ok": bool(ready),
        "question": question,
        "research_plan": research_plan,
        "lineage_summary": lineage_summary,
        "findings": survivors,
        "plays": filtered["allowed"],
        "ready_to_execute": ready,
        "blocked": filtered["blocked"],
        "allowed_count": filtered["allowed_count"],
        "blocked_count": filtered["blocked_count"],
        "ready_count": len(ready),
        "noise_dropped": noise_dropped,
        "lane_audit": lane_audit,
        "bayesian": bayesian,
        "fetch_records": fetch_records,
        "indexes_hit": indexes,
        "ms": round((time.monotonic() - started) * 1000.0, 1),
    }
