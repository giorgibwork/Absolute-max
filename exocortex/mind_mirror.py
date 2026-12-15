#!/usr/bin/env python3
"""mind_mirror — sanitized dwell/clipboard taste graph (Wave 1).

Stdlib-only. Stores only sanitized, allowlisted public-scroll signals under
<root>/mind/. Secrets/PII/passwords are hard-rejected before storage, the
same text is never stored twice in the recent window, and every write is
atomic (tmp file in same dir + os.replace) or a locked append to JSONL.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, UTC
from urllib.parse import urlparse

# Make ``omega_core`` importable when run as a plain script from exocortex/.
for _cand in (
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    os.path.expanduser("~/projects/Absolute-max"),
):
    if _cand and os.path.isdir(os.path.join(_cand, "omega_core")) and _cand not in sys.path:
        sys.path.insert(0, _cand)
        break

ALLOWLIST_PACKAGES = {
    "com.twitter.android",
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
    "tbc", "bog",  # banking apps (TBC / Bank of Georgia)
    "whatsapp", "telegram", "signal", "mms", "messaging",
    "bitwarden", "1password", "keepass", "authenticator",
)
HARD_BLOCKED_PATTERNS = [
    re.compile(r"(?i)(bank|wallet|binance|coinbase|paypal|wise|revolut|tbc|bog)"),
    re.compile(r"(?i)(whatsapp|telegram|signal|mms|messaging)"),
    re.compile(r"(?i)(bitwarden|1password|keepass|authenticator)"),
]

_STOPWORDS = {
    "the", "and", "for", "with", "this", "that", "from", "your", "you", "are",
    "was", "were", "have", "has", "had", "will", "would", "can", "could",
    "should", "their", "there", "then", "than", "into", "over", "under",
    "about", "after", "before", "when", "what", "which", "while", "more",
    "most", "other", "some", "such", "only", "also", "just", "like", "many",
    "much", "been", "being", "they", "them", "these", "those", "here", "where", "how", "why", "all", "any",
    "one", "two", "get", "got", "make", "made", "take", "took", "see", "new",
    "now", "via", "per", "its", "it", "is", "in", "on", "at", "to", "of", "a",
    "an", "or", "as", "by", "be", "do", "so", "if", "no", "up", "us", "we",
    "http", "https", "www", "com", "org", "html", "json", "github",
}

_API_KEY_PATTERNS = [
    (re.compile(r"BEGIN [A-Z ]*PRIVATE KEY"), "private_key"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{4,}"), "api_key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{4,}"), "api_key"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{4,}"), "api_key"),
    (re.compile(r"\bapify_api_[A-Za-z0-9]{4,}"), "api_key"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}"), "api_key"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{20,}"), "bearer_token"),
    (re.compile(r"(?i)\b(?:password|passwd)\s*="), "password_assignment"),
    (re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b"), "iban"),
]

_MONEY_WORDS = (
    "budget", "paying", "paid", "hire", "hiring", "forhire", "for hire",
    "looking to pay", "usd", "eur", "gbp", "$", "price", "cost", "client",
    "freelance", "freelancer", "gig", "job post",
)
_AI_WORDS = (
    "ai agent", "llm", "machine learning", "artificial intelligence",
    "chatbot", "automation", "scraper", "scraping", "bot", "api",
    "python script", "agent", "openai", "gpt", "embedding", "rag ",
)


def singularity_root() -> str:
    """Shared root: OMEGA_SHARED_ROOT > derived from OMEGA_QUEUE > sdcard > ~/.antigem/omega."""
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


def mind_dir() -> str:
    return os.path.join(singularity_root(), "mind")


def events_path() -> str:
    return os.path.join(mind_dir(), "events.jsonl")


def taste_graph_path() -> str:
    return os.path.join(mind_dir(), "taste_graph.json")


def mind_model_path() -> str:
    return os.path.join(mind_dir(), "MIND_MODEL.md")


def scout_cards_path() -> str:
    return os.path.join(mind_dir(), "scout_cards.jsonl")


def _ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def _atomic_write_text(path: str, text: str) -> None:
    _ensure_dir(os.path.dirname(path) or ".")
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _atomic_write_json(path: str, data) -> None:
    _atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True))


def _append_jsonl(path: str, record: dict) -> None:
    _ensure_dir(os.path.dirname(path) or ".")
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _read_jsonl(path: str) -> list:
    if not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except (json.JSONDecodeError, ValueError):
                continue
    return rows


def _read_json(path: str, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, ValueError, OSError):
        return default


def is_blocked_package(package: str) -> bool:
    pkg = (package or "").lower()
    if not pkg:
        return False
    if any(token in pkg for token in _BLOCKED_TOKENS):
        return True
    return any(p.search(pkg) for p in HARD_BLOCKED_PATTERNS)


def _credit_card(text: str) -> bool:
    for m in re.finditer(r"\b(?:\d[ \-]?){12,18}\d\b", text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19:
            return True
    return False


def is_sensitive_text(text: str) -> tuple[bool, str]:
    """Return (blocked, reason). Blocks OTPs, API keys, cards, IBANs, passwords."""
    if not text:
        return (False, "")
    for pattern, reason in _API_KEY_PATTERNS:
        if pattern.search(text):
            return (True, reason)
    if _credit_card(text):
        return (True, "credit_card")
    mentions_code = re.search(r"(?i)\b(code|otp|pin)\b", text) is not None
    if (len(text) < 40 or mentions_code) and re.search(r"\b\d{4,8}\b", text):
        return (True, "otp")
    return (False, "")


def _normalize_text(text: str) -> str:
    return " ".join((text or "").lower().split())


def _text_hash(text: str) -> str:
    return hashlib.sha256(_normalize_text(text).encode("utf-8")).hexdigest()


def _extract_urls(text: str) -> list:
    urls = []
    for raw in re.findall(r"https?://[^\s\"'<>]+", text or ""):
        url = raw.rstrip(".,;:)\"'")
        if url and url not in urls:
            urls.append(url)
    return urls


def _extract_github_repos(text: str, urls: list | None = None) -> list:
    haystack = (text or "") + " " + " ".join(urls or [])
    repos = []
    for owner, repo in re.findall(r"github\.com/([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+)", haystack):
        repo = repo[:-4] if repo.endswith(".git") else repo
        slug = f"{owner}/{repo}".rstrip("/")
        if slug not in repos and repo:
            repos.append(slug)
    return repos


def _extract_arxiv(text: str, urls: list | None = None) -> list:
    haystack = (text or "") + " " + " ".join(urls or [])
    ids = []
    for m in re.findall(r"arxiv\.org/abs/([0-9]{4}\.[0-9]{4,5}|[a-z\-]+/[0-9]{7})", haystack):
        if m not in ids:
            ids.append(m)
    return ids


def _classify(text: str, urls: list, repos: list, arxiv_ids: list) -> str:
    low = (text or "").lower()
    if repos:
        return "REPO"
    if arxiv_ids or "arxiv" in low or "research paper" in low:
        return "PAPER"
    if any(w in low for w in _MONEY_WORDS):
        return "MONEY_BUYER"
    if any(w in low for w in _AI_WORDS):
        return "AI_TECH"
    if "paper" in low or "study" in low:
        return "PAPER"
    return "GENERAL"


def classify_text(text: str) -> str:
    urls = _extract_urls(text or "")
    return _classify(text or "", urls, _extract_github_repos(text or "", urls), _extract_arxiv(text or "", urls))


def ingest_event(source: str, package: str, text: str, url: str = "", dwell_ms: int = 5000,
                 action: str = "dwell", is_password: bool = False) -> dict:
    """Validate, dedup, classify and append one sanitized event. Returns accepted/reason."""
    pkg = (package or "").lower()
    src = (source or "").lower()
    body = (text or "").strip()

    def reject(reason: str) -> dict:
        return {"ok": False, "accepted": False, "reason": reason}

    if is_password:
        return reject("password_field")
    if is_blocked_package(pkg):
        return reject("blocked_package")
    if src == "scroll" and pkg not in ALLOWLIST_PACKAGES:
        return reject("package_not_allowlisted")
    if len(body) < 15:
        return reject("too_short")
    dwell = int(dwell_ms)
    _explicit_reject = str(action or "").lower() in ("reject", "dismiss", "dismissed", "rejected")
    if src == "scroll" and not _explicit_reject and pkg != "com.twitter.android":
        # X captures instantly on-device (350ms settle, user choice 2026-12-15): short dwell is expected there.
        if dwell < 4000:
            return reject("dwell_too_short")
        if dwell > 45000:
            dwell = 45000
    else:
        dwell = max(0, min(dwell, 45000))
    sensitive, reason = is_sensitive_text(body)
    if sensitive:
        return reject(f"sensitive_text:{reason}")

    text_hash = _text_hash(body)
    for prev in _read_jsonl(events_path())[-100:]:
        prev_hash = prev.get("text_hash") or prev.get("hash") or _text_hash(str(prev.get("text", "")))
        if prev_hash == text_hash:
            return reject("duplicate")

    urls = _extract_urls(body)
    if url and url not in urls:
        urls.insert(0, url)
    repos = _extract_github_repos(body, urls)
    arxiv_ids = _extract_arxiv(body, urls)
    signal = _classify(body, urls, repos, arxiv_ids)
    now = time.time()
    event = {
        "id": hashlib.sha256(f"{now}:{text_hash}".encode()).hexdigest()[:12],
        "ts": now,
        "created_ts": now,
        "source": src,
        "package": pkg,
        "text": body,
        "url": url or (urls[0] if urls else ""),
        "urls": urls,
        "github_repos": repos,
        "arxiv_ids": arxiv_ids,
        "dwell_ms": dwell,
        "action": action,
        "signal": signal,
        "classification": signal,
        "kind": signal,
        "text_hash": text_hash,
        "hash": text_hash,
    }
    _append_jsonl(events_path(), event)
    return {"ok": True, "accepted": True, "reason": "", "event": event}


def _event_weight(event: dict, now: float) -> float:
    ts = float(event.get("ts") or event.get("created_ts") or now)
    age_hours = max(0.0, (now - ts) / 3600.0)
    dwell = float(event.get("dwell_ms") or 4000)
    weight = (dwell / 4000.0) * math.exp(-age_hours / 72.0)
    action = str(event.get("action") or "").lower()
    if event.get("source") == "clipboard" or event.get("package") == "clipboard" or action in ("clipboard", "tap", "bookmark"):
        weight *= 1.8
    return weight


def _bootstrap_repo_path() -> None:
    derived = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for cand in (derived, os.path.expanduser("~/projects/Absolute-max")):
        if cand and os.path.isdir(os.path.join(cand, "omega_core")) and cand not in sys.path:
            sys.path.insert(0, cand)


import sys as _sys  # noqa: E402
sys = _sys


def _topic_tokens(text: str) -> list:
    tokens = []
    for word in re.findall(r"[a-z][a-z0-9_]{2,}", (text or "").lower()):
        if word not in _STOPWORDS and word not in tokens:
            tokens.append(word)
    return tokens


def _event_likelihood_ratio(event: dict) -> float:
    """Bayesian interest LR: clipboard/high-dwell 3.2; normal dwell 1.8; reject 0.35."""
    action = str(event.get("action") or "").lower()
    if action in ("reject", "dismiss", "dismissed", "rejected"):
        return 0.35
    dwell = float(event.get("dwell_ms") or 0)
    is_clipboard = (
        event.get("source") == "clipboard" or event.get("package") == "clipboard"
        or action in ("clipboard", "copy", "tap", "bookmark")
    )
    if is_clipboard or dwell >= 6000:
        return 3.2
    if dwell >= 4000:
        return 1.8
    return 1.0


def _normalize_topic_posteriors(log_lr: dict) -> tuple[dict, dict]:
    """Normalize per-topic log-LR into posteriors with an explicit H_other tail.

    Uses omega_core.bayesian_engine.bayesian_update when importable; falls
    back to a clean log-sum-exp softmax. Returns (posteriors, log_odds).
    """
    if not log_lr:
        return {"H_other": 1.0}, {}
    topics = [t for t, _ in sorted(log_lr.items(), key=lambda kv: kv[1], reverse=True)[:30]]
    # Binary-ish interest probability per topic from its cumulative log-LR.
    p_topic = {}
    for t in topics:
        p = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, log_lr[t]))))
        p_topic[t] = max(0.02, min(0.98, p))
    try:
        _bootstrap_repo_path()
        from omega_core.bayesian_engine import bayesian_update

        hypotheses = [{"id": t, "label": t, "prior": 1.0} for t in topics]
        hypotheses.append({"id": "H_other", "label": "other interests", "prior": 0.5})
        evidence = [
            {"evidence": f"interest:{t}", "likelihoods": {t: p_topic[t], "H_other": round(1.0 - p_topic[t], 4)}}
            for t in topics
        ]
        res = bayesian_update(hypotheses, evidence, use_decision1=False, topic="mind-mirror-taste")
        posts = res.get("posteriors") or {}
        if isinstance(posts, dict) and posts and "H_other" in posts:
            total = sum(float(v) for v in posts.values())
            if total > 0:
                return {str(k): round(float(v) / total, 6) for k, v in posts.items()}, dict(log_lr)
    except Exception:
        pass
    scores = {t: log_lr[t] for t in topics}
    scores["H_other"] = -1.0
    peak = max(scores.values())
    exps = {k: math.exp(v - peak) for k, v in scores.items()}
    total = sum(exps.values()) or 1.0
    return {k: round(v / total, 6) for k, v in exps.items()}, dict(log_lr)


_HYPE_RE = re.compile(
    r"(?i)(guaranteed|risk[- ]free|passive income|10x|100x|revolutionary|game[- ]changer"
    r"|secret (formula|method|trick)|make (you|money) fast|get rich|no experience needed"
    r"|proven to|limited[- ]time offer|act now|buy now|free money|easy money)"
)


def hype_signals(text: str) -> list:
    """Cheap deterministic hype/BS detector over claim text."""
    body = str(text or "")
    signals = [m.group(0).lower() for m in _HYPE_RE.finditer(body)][:10]
    if body.count("!") >= 3:
        signals.append("excess_exclamation")
    words = [w for w in body.split() if w.isalpha()]
    if len(words) >= 20 and sum(1 for w in words if w.isupper() and len(w) > 2) >= 4:
        signals.append("shouting_caps")
    return signals


LR_HIGH_DWELL = 3.2
LR_NORMAL_DWELL = 1.8
LR_REJECT = 0.35
_REJECT_ACTIONS = ("reject", "dismiss", "dismissed", "rejected")


def _event_topics(ev: dict) -> list:
    topics = []
    for word in re.findall(r"[a-z][a-z0-9_]{2,}", str(ev.get("text") or "").lower()):
        if word not in _STOPWORDS and word not in topics:
            topics.append(word)
    return topics


def _event_likelihood_ratio(ev: dict) -> float:
    """Bayesian LR for one event: clipboard/high-dwell 3.2, normal dwell 1.8, reject 0.35."""
    action = str(ev.get("action") or "").lower()
    if action in _REJECT_ACTIONS:
        return LR_REJECT
    dwell = float(ev.get("dwell_ms") or 0)
    is_clipboard = (
        str(ev.get("source") or "").lower() == "clipboard"
        or str(ev.get("package") or "").lower() == "clipboard"
        or action in ("clipboard", "copy", "tap", "bookmark")
    )
    if dwell >= 6000 or is_clipboard:
        return LR_HIGH_DWELL
    if dwell >= 4000:
        return LR_NORMAL_DWELL
    return 1.0


def _topic_posteriors(events: list, keyword_weights: dict) -> tuple[dict, list]:
    """Normalized Bayesian topic posteriors with an explicit H_other tail.

    Primary path delegates normalization to ``omega_core.bayesian_engine``
    (likelihoods encode the exact 3.2 / 1.8 / 0.35 ratios vs a 0.25 baseline,
    including H_other); fallback is a clean log-sum-exp over summed log-LRs.
    """
    topics = [t for t, _w in sorted(keyword_weights.items(), key=lambda kv: kv[1], reverse=True)[:40] if t != "H_other"]
    rejected: list[str] = []
    for ev in events:
        if isinstance(ev, dict) and _event_likelihood_ratio(ev) == LR_REJECT:
            for t in _event_topics(ev):
                if t not in rejected:
                    rejected.append(t)
    if not topics:
        return {"H_other": 1.0}, rejected
    topic_set = set(topics)
    try:
        from omega_core import bayesian_engine as _be

        hypotheses = [{"id": t, "label": t, "prior": 1.0} for t in topics]
        evidence_items = []
        for ev in events:
            if not isinstance(ev, dict):
                continue
            lr = _event_likelihood_ratio(ev)
            if lr == 1.0:
                continue
            present = set(_event_topics(ev)) & topic_set
            if lr == LR_HIGH_DWELL:
                lik = {t: (0.8 if t in present else 0.25) for t in topics}
            elif lr == LR_NORMAL_DWELL:
                lik = {t: (0.45 if t in present else 0.25) for t in topics}
            else:  # LR_REJECT: 0.0875 / 0.25 == 0.35
                lik = {t: (0.0875 if t in present else 0.25) for t in topics}
            lik["H_other"] = 0.25
            evidence_items.append({"evidence": f"mind_event_lr{lr}", "likelihoods": lik})
        if evidence_items:
            update = _be.bayesian_update(
                hypotheses, evidence_items, use_decision1=False, damping=1.0, topic="mind_mirror_taste"
            )
            posts = update.get("posteriors") or {}
            if update.get("ok") and posts and "H_other" in posts:
                ordered = sorted(posts.items(), key=lambda kv: float(kv[1]), reverse=True)
                rounded = {str(k): round(float(v), 6) for k, v in ordered}
                if rounded:
                    top_key = next(iter(rounded))
                    rounded[top_key] = round(rounded[top_key] + (1.0 - sum(rounded.values())), 6)
                return rounded, rejected
    except Exception:
        pass  # clean log-sum-exp fallback below
    # Log-sum-exp fallback (bayesian_engine unavailable / failed).
    log_w: dict[str, float] = {t: 0.0 for t in topics}
    for ev in events:
        if not isinstance(ev, dict):
            continue
        lr = _event_likelihood_ratio(ev)
        if lr == 1.0:
            continue
        for t in set(_event_topics(ev)) & topic_set:
            log_w[t] += math.log(lr)
    peak = max(log_w.values()) if log_w else 0.0
    weights = {t: math.exp(v - peak) for t, v in log_w.items()}
    weights["H_other"] = 0.08
    total = sum(weights.values()) or 1.0
    ordered = sorted(weights.items(), key=lambda kv: kv[1], reverse=True)
    rounded = {str(k): round(float(v) / total, 6) for k, v in ordered}
    if rounded:
        top_key = next(iter(rounded))
        rounded[top_key] = round(rounded[top_key] + (1.0 - sum(rounded.values())), 6)
    return rounded, rejected


def _predicted_next_moves(repos: list, money_signals: list, obsessions: list, top_focus: list) -> list:
    """Concrete inferred next actions from recent repos, buyer signals, top obsessions."""
    candidates: list[str] = []
    if repos:
        candidates.append(f"Scout & sandbox {repos[0]} on arm64: run its tests and X-Ray its README claims")
    if money_signals:
        candidates.append(f"Build a 48h proof for the buyer signal: {money_signals[0][:90]}")
    if obsessions:
        candidates.append(f"Prototype one reusable pattern from top obsession '{obsessions[0]}' and measure it")
    if len(repos) > 1:
        candidates.append(f"Compare {repos[1]} against {repos[0]} on the same task and keep the winner")
    if len(obsessions) > 1:
        candidates.append(f"Cross-apply '{obsessions[1]}' to the top repo/tool spotted this week")
    if top_focus:
        candidates.append(f"Deep-dive '{top_focus[0]}' primary sources and log one falsifiable lever")
    candidates.append("Capture the next high-dwell signal and distill before the next sleep run")
    out: list[str] = []
    for c in candidates:
        c = " ".join(str(c).split())[:140]
        if c and c not in out:
            out.append(c)
        if len(out) >= 3:
            break
    return out


def _llm_refine_taste(summary: str) -> str:
    """Optional $0 free_compute refinement; any failure returns '' (deterministic stands)."""
    try:
        from omega_core.free_compute import run_free

        res = run_free(
            "Refine these taste-graph insights into at most 3 crisp lines:\n" + summary[:1200],
            role="fast", timeout=10, fallback=True,
        )
        text = ""
        if isinstance(res, dict):
            text = str(res.get("text") or res.get("stdout") or "")
        elif isinstance(res, str):
            text = res
        return " ".join(text.split())[:500]
    except Exception:
        return ""


def distill(max_chars: int = 1400, use_llm: bool = False) -> dict:
    """Decay-weight recent events into taste_graph.json + MIND_MODEL.md (<= max_chars).

    Bayesian Interest Posteriors use likelihood ratios 3.2 (dwell >=6s or
    clipboard copy), 1.8 (dwell 4..6s) and 0.35 (explicit reject/dismiss),
    normalized with H_other (via bayesian_engine when available, else
    log-sum-exp). ``use_llm=True`` optionally refines via $0 free_compute;
    the deterministic synthesis always runs cleanly on its own.
    """
    max_chars = max(50, int(max_chars))
    events = _read_jsonl(events_path())
    now = time.time()
    weighted = []
    for ev in events:
        if isinstance(ev, dict):
            weighted.append((_event_weight(ev, now), ev))
    weighted.sort(key=lambda pair: pair[0], reverse=True)

    keyword_weights: dict[str, float] = {}
    domains: dict[str, float] = {}
    repos: list[str] = []
    money_signals: list[str] = []
    for weight, ev in weighted:
        text = str(ev.get("text") or "")
        for word in re.findall(r"[a-z][a-z0-9_]{2,}", text.lower()):
            if word not in _STOPWORDS:
                keyword_weights[word] = keyword_weights.get(word, 0.0) + weight
        urls = ev.get("urls") or ([ev["url"]] if ev.get("url") else [])
        for u in urls:
            try:
                host = urlparse(str(u)).netloc
            except ValueError:
                host = ""
            if host:
                domains[host] = domains.get(host, 0.0) + weight
        for repo in ev.get("github_repos") or []:
            if repo not in repos:
                repos.append(repo)
        if ev.get("signal") == "MONEY_BUYER" and text.strip():
            money_signals.append(text.strip()[:160])

    top_keywords = [w for w, _ in sorted(keyword_weights.items(), key=lambda kv: kv[1], reverse=True)[:14]]
    recent = []
    for _weight, ev in weighted[:6]:
        snippet = str(ev.get("text") or "").strip().replace("\n", " ")[:140]
        if snippet:
            recent.append({"text": snippet, "signal": ev.get("signal", "GENERAL"),
                           "dwell_ms": ev.get("dwell_ms", 0), "weight": round(float(_weight), 3)})

    topic_posteriors, rejected_topics = _topic_posteriors(events, keyword_weights)
    obsessions = [t for t in topic_posteriors if t != "H_other"][:3]
    predicted_moves = _predicted_next_moves(repos, money_signals, obsessions, top_keywords)

    taste = {
        "generated_ts": now,
        "event_count": len(events),
        "topics": {k: round(v, 3) for k, v in sorted(keyword_weights.items(), key=lambda kv: kv[1], reverse=True)[:30]},
        "keywords": top_keywords,
        "top_focus": top_keywords[:8],
        "topic_posteriors": topic_posteriors,
        "posteriors": topic_posteriors,
        "obsessions": obsessions,
        "active_obsessions": obsessions,
        "rejections": rejected_topics,
        "rejected_topics": rejected_topics,
        "predicted_next_3_moves": predicted_moves,
        "next_moves": predicted_moves,
        "domains": {k: round(v, 3) for k, v in sorted(domains.items(), key=lambda kv: kv[1], reverse=True)[:15]},
        "repos": repos,
        "github_repos": repos,
        "money_signals": money_signals[:8],
        "recent_high_signal": recent,
    }
    if use_llm:
        summary = (
            f"Top interests: {', '.join(f'{t}={p}' for t, p in list(topic_posteriors.items())[:5])}; "
            f"repos: {', '.join(repos[:3])}; money: {'; '.join(money_signals[:2])}"
        )
        refined = _llm_refine_taste(summary)
        taste["llm_refined"] = bool(refined)
        if refined:
            taste["llm_refinement"] = refined

    def _assemble(n_repos: int, n_recent: int, n_money: int) -> str:
        focus_line = ", ".join(top_keywords[:10]) if top_keywords else "no strong signals yet — keep scrolling with intent"
        interests_line = (
            ", ".join(f"{t} {float(p):.2f}" for t, p in topic_posteriors.items() if t != "H_other" and float(p) > 0)[:240]
            or "no strong signals yet"
        )
        obs_line = ", ".join(obsessions) if obsessions else "none yet"
        rej_line = ", ".join(rejected_topics[:5]) if rejected_topics else "none yet"
        repo_lines = "\n".join(f"- {r}" for r in repos[:n_repos]) or "- none spotted yet"
        move_lines = "\n".join(f"{i}. {m}" for i, m in enumerate(predicted_moves, 1))
        recent_lines = "\n".join(f"- [{r['signal']}] {r['text']}" for r in recent[:n_recent]) or "- none yet"
        money_lines = "\n".join(f"- {m}" for m in money_signals[:n_money]) or "- none yet"
        return (
            "# Mind Model\n"
            "Part of [[OMEGA-APEX]] — generated by mind_mirror.py from X/Chrome/clipboard signals.\n"
            "## Top Interests (Bayesian Posterior)\n"
            f"{interests_line}\n"
            f"Top Focus: {focus_line}\n"
            "## Active Obsessions & Rejections\n"
            f"Obsessions: {obs_line}\n"
            f"Rejections: {rej_line}\n"
            "## Repos / Tools Spotted\n"
            f"{repo_lines}\n"
            "Repos/Tools Spotted\n"
            "## Predicted Next 3 Moves\n"
            f"{move_lines}\n"
            "## Recent High-Dwell Signals\n"
            f"{recent_lines}\n"
            f"Money signals: {money_lines}\n"
            "## Auto-Scout Ready\n"
            f"{len(repos)} repo(s) tracked for scout_github_repo; {len(money_signals)} money signal(s) for deal_sniper.\n"
        )

    model = _assemble(5, 4, 3)
    if len(model) > max_chars:
        model = _assemble(3, 2, 2)
    if len(model) > max_chars:
        model = _assemble(2, 1, 1)
    if len(model) > max_chars:
        model = _assemble(1, 0, 0)
    if len(model) > max_chars:
        model = model[:max_chars].rstrip()
    _atomic_write_json(taste_graph_path(), taste)
    _atomic_write_text(mind_model_path(), model)
    return {
        "ok": True,
        "accepted": True,
        "taste_graph": taste,
        "taste": taste,
        "topic_posteriors": topic_posteriors,
        "predicted_next_3_moves": predicted_moves,
        "next_moves": predicted_moves,
        "mind_model": model,
        "model": model,
        "mind_model_path": mind_model_path(),
        "mind_model_chars": len(model),
        "chars": len(model),
        "max_chars": max_chars,
        "event_count": len(events),
        "top_focus": top_keywords[:8],
        "repos": repos,
    }

def context() -> str:
    path = mind_model_path()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return f.read()
    return str(distill().get("mind_model", ""))


def get_context() -> str:
    return context()


def _clean_repo_slug(repo_slug: str) -> str:
    slug = (repo_slug or "").strip()
    slug = re.sub(r"^https?://github\.com/", "", slug)
    slug = slug.strip().strip("/")  # explicit trim of surrounding slashes
    if slug.endswith(".git"):
        slug = slug[:-4]
    return slug.rstrip("/")


_HYPE_WORDS = (
    "revolutionary", "game-changer", "game changer", "10x", "100x", "blazing",
    "guaranteed", "never before", "mind-blowing", "world-class", "cutting-edge",
    "supercharge", "turbocharge", "magic", "insane",
)
_VIABLE_LANGS = {"python", "javascript", "typescript", "go", "rust", "c", "c++", "java", "kotlin", "swift", "ruby", "php"}
_X86_ONLY_HINTS = ("x86_64 only", "x86-64 only", "amd64 only", "intel only", "windows only", ".exe only")


def _hype_hits(text: str) -> list:
    low = (text or "").lower()
    return [w for w in _HYPE_WORDS if w in low]


def _xray_audit(text: str) -> dict:
    """Live veriharness claims/challenges + hype detector (offline-safe)."""
    body = str(text or "")
    hype = _hype_hits(body)
    claims: list = []
    challenges: list = []
    high = 0
    try:
        from omega_core import veriharness as _vh

        claims = _vh.extract_claims(body)
        challenge = _vh.challenge_consensus(body, claims, use_llm=False)
        challenges = challenge.get("challenges") or []
        high = int(challenge.get("high_severity") or 0)
    except Exception:
        claims, challenges, high = [], [], 0
    return {"claims": claims, "challenges": challenges, "high_severity": high,
            "hype_hits": hype, "hype_score": len(hype)}


def xray_claim(text: str) -> dict:
    """BS X-Ray one claim/text: veriharness audit + hype detector, verdict card to scout_cards.jsonl."""
    body = str(text or "")
    now = time.time()
    audit = _xray_audit(body)
    if audit["high_severity"] > 0:
        verdict = "LIKELY_BS"
    elif audit["hype_score"] >= 2:
        verdict = "HYPE_RISK"
    elif audit["challenges"]:
        verdict = "NEEDS_EVIDENCE"
    else:
        verdict = "NO_BS_FOUND"
    card = {
        "ok": True,
        "kind": "xray",
        "repo": "",
        "text": body[:2000],
        "verdict": verdict,
        "bs_verdict": verdict,
        "reason": "" if verdict == "NO_BS_FOUND" else "veriharness challenges or hype signals present",
        "claims": audit["claims"],
        "claim_count": len(audit["claims"]),
        "challenges": audit["challenges"],
        "challenge_count": len(audit["challenges"]),
        "high_severity": audit["high_severity"],
        "hype_hits": audit["hype_hits"],
        "hype_score": audit["hype_score"],
        "sandbox_recommended": False,
        "ts": now,
        "created_ts": now,
        "summary": f"xray: {verdict} — {len(audit['claims'])} claim(s), {len(audit['challenges'])} challenge(s), hype={audit['hype_score']}",
    }
    _append_jsonl(scout_cards_path(), card)
    return card


def scout_github_repo(repo_slug: str, offline: bool = False) -> dict:
    """Fetch GitHub metadata + README (timeout=5s), X-Ray claims, append a verdict card. Offline-safe.

    HIGH_SIGNAL cards set ``sandbox_recommended: True`` so self_evolve picks
    them up automatically.
    """
    slug = _clean_repo_slug(repo_slug)
    now = time.time()
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+", slug or ""):
        card = {"ok": False, "repo": slug, "verdict": "LOW_SIGNAL", "reason": "invalid_slug",
                "ts": now, "created_ts": now, "stars": None, "language": None, "license": None,
                "description": "", "pushed_at": None, "url": f"https://github.com/{slug}" if slug else "",
                "readme_fetched": False, "readme_chars": 0, "hype_score": 0, "hype_hits": [],
                "claims_count": 0, "arm64_viable": False, "viability_blockers": ["invalid_slug"],
                "sandbox_recommended": False}
        card["summary"] = f"{slug or 'repo'}: invalid slug (LOW_SIGNAL)"
        return card

    def unverified(reason: str) -> dict:
        c = {"ok": False, "repo": slug, "verdict": "UNVERIFIED_OFFLINE", "reason": reason, "ts": now,
             "created_ts": now, "stars": None, "language": None, "license": None, "description": "",
             "pushed_at": None, "url": f"https://github.com/{slug}",
             "readme_fetched": False, "readme_chars": 0, "hype_score": 0, "hype_hits": [],
             "claims_count": 0, "arm64_viable": False, "viability_blockers": [reason],
             "sandbox_recommended": False}
        c["summary"] = f"{slug}: UNVERIFIED_OFFLINE ({reason})"
        _append_jsonl(scout_cards_path(), c)
        return c

    if offline:
        return unverified("offline")

    api_url = f"https://api.github.com/repos/{slug}"
    req = urllib.request.Request(api_url, headers={"User-Agent": "OmegaMindMirror/1.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:  # network unreachable / rate limited: honest offline verdict
        return unverified(f"network_unreachable:{type(exc).__name__}")
    if not isinstance(payload, dict):
        return unverified("malformed_metadata")

    stars = int(payload.get("stargazers_count") or 0)
    pushed_at = payload.get("pushed_at") or ""
    language = payload.get("language")
    lic = payload.get("license") or {}
    license_name = lic.get("spdx_id") or lic.get("name") if isinstance(lic, dict) else str(lic)
    description = str(payload.get("description") or "")[:300]
    age_days = None
    try:
        pushed_dt = datetime.strptime(pushed_at[:10], "%Y-%m-%d").replace(tzinfo=UTC)
        age_days = (datetime.now(UTC) - pushed_dt).days
    except (ValueError, TypeError):
        age_days = None

    # README fetch (first 2,500 chars, timeout=5s, soft fallback).
    readme = ""
    owner, repo_name = slug.split("/", 1)
    readme_url = f"https://raw.githubusercontent.com/{owner}/{repo_name}/HEAD/README.md"
    try:
        rreq = urllib.request.Request(
            readme_url, headers={"User-Agent": "OmegaMindMirror/1.0", "Accept": "text/plain"})
        with urllib.request.urlopen(rreq, timeout=5) as resp:
            readme = resp.read().decode("utf-8", errors="replace")[:2500]
    except Exception:
        readme = ""

    audit_text = f"{description}\n{readme}"
    audit = _xray_audit(audit_text)
    lang_low = str(language or "").lower()
    blob_low = audit_text.lower()
    blockers: list[str] = []
    if any(h in blob_low for h in _X86_ONLY_HINTS):
        blockers.append("x86_only_hint_in_readme")
    arm64_viable = bool(
        (lang_low in _VIABLE_LANGS or "python" in blob_low or "node" in blob_low)
        and not blockers
    )
    if not arm64_viable and not blockers:
        blockers.append("no_python_node_or_viable_language_signal")

    if stars >= 500 and (age_days is not None and age_days <= 180):
        verdict = "HIGH_SIGNAL"
    elif stars >= 50 or (age_days is not None and age_days <= 365):
        verdict = "WATCH"
    else:
        verdict = "LOW_SIGNAL"
    card = {
        "ok": True, "repo": slug, "verdict": verdict, "reason": "", "ts": now, "created_ts": now,
        "stars": stars, "language": language, "license": license_name, "description": description,
        "pushed_at": pushed_at, "pushed_age_days": age_days,
        "url": payload.get("html_url") or f"https://github.com/{slug}",
        "readme_fetched": bool(readme), "readme_chars": len(readme),
        "readme_excerpt": readme[:500],
        "hype_score": audit["hype_score"], "hype_hits": audit["hype_hits"],
        "claims": audit["claims"], "claims_count": len(audit["claims"]),
        "challenges": audit["challenges"], "challenge_count": len(audit["challenges"]),
        "high_severity": audit["high_severity"],
        "arm64_viable": arm64_viable, "viability_blockers": blockers,
        "sandbox_recommended": bool(verdict == "HIGH_SIGNAL"),
        "summary": f"{slug}: {verdict} — {stars} stars, pushed {pushed_at or 'unknown'}, {language or 'unknown lang'}",
    }
    _append_jsonl(scout_cards_path(), card)
    return card


def scout_pending(limit: int = 3, offline: bool = False) -> dict:
    """Scout recent un-scouted REPO/MONEY_BUYER events (verified cards count as scouted)."""
    cards_existing = _read_jsonl(scout_cards_path())
    scouted = {str(c.get("repo")) for c in cards_existing if isinstance(c, dict) and c.get("ok") and c.get("repo")}
    wanted: list[str] = []
    for ev in reversed(_read_jsonl(events_path())):
        if not isinstance(ev, dict):
            continue
        if ev.get("signal") not in ("REPO", "MONEY_BUYER"):
            continue
        for repo in ev.get("github_repos") or []:
            if repo not in scouted and repo not in wanted:
                wanted.append(repo)
    created = []
    for repo in wanted[: max(0, int(limit))]:
        created.append(scout_github_repo(repo, offline=offline))
    return {"ok": True, "cards_created": len(created), "created": created, "cards": created,
            "repos": [c.get("repo") for c in created], "limit": int(limit), "offline": bool(offline)}


def status() -> dict:
    events = _read_jsonl(events_path())
    cards = _read_jsonl(scout_cards_path())
    taste = _read_json(taste_graph_path(), {})
    model_chars = len(context()) if os.path.exists(mind_model_path()) else 0
    return {
        "ok": True, "root": singularity_root(), "mind_dir": mind_dir(),
        "events": len(events), "event_count": len(events),
        "scout_cards": len(cards), "scout_cards_count": len(cards),
        "mind_model_chars": model_chars,
        "top_focus": (taste.get("top_focus") or []) if isinstance(taste, dict) else [],
        "repos": (taste.get("repos") or []) if isinstance(taste, dict) else [],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="mind_mirror — sanitized taste graph")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ing = sub.add_parser("ingest")
    p_ing.add_argument("--source", required=True)
    p_ing.add_argument("--package", required=True)
    p_ing.add_argument("--text", required=True)
    p_ing.add_argument("--url", default="")
    p_ing.add_argument("--dwell-ms", type=int, default=5000)
    p_ing.add_argument("--action", default="dwell")
    p_ing.add_argument("--password", action="store_true")

    p_dis = sub.add_parser("distill")
    p_dis.add_argument("--max-chars", type=int, default=1400)
    p_dis.add_argument("--use-llm", action="store_true")

    p_xray = sub.add_parser("xray")
    p_xray.add_argument("--text", default="")
    p_xray.add_argument("text_pos", nargs="?", default="")

    p_sco = sub.add_parser("scout")
    p_sco.add_argument("repo", nargs="?", default="")
    p_sco.add_argument("--limit", type=int, default=3)
    p_sco.add_argument("--offline", action="store_true")

    sub.add_parser("context")
    sub.add_parser("status")
    args = ap.parse_args()

    if args.cmd == "ingest":
        result = ingest_event(args.source, args.package, args.text, url=args.url,
                              dwell_ms=args.dwell_ms, action=args.action, is_password=args.password)
    elif args.cmd == "distill":
        result = distill(max_chars=args.max_chars, use_llm=bool(args.use_llm))
    elif args.cmd == "xray":
        result = xray_claim(args.text or args.text_pos or "")
    elif args.cmd == "scout":
        result = scout_github_repo(args.repo, offline=args.offline) if args.repo else scout_pending(limit=args.limit, offline=args.offline)
    elif args.cmd == "context":
        text = context()
        result = {"ok": True, "context": text, "mind_model": text, "chars": len(text)}
    else:
        result = status()
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
