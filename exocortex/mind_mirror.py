#!/usr/bin/env python3
"""mind_mirror — sanitized dwell/clipboard taste graph (Wave 1).

Stdlib-only. Stores only sanitized, allowlisted public-scroll signals under
<root>/mind/. Secrets/PII/passwords are hard-rejected before storage, the
same text is never stored twice in the recent window, and every write is
atomic (tmp file in same dir + os.replace) or a locked append to JSONL.
"""
from __future__ import annotations

import logging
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
import urllib.parse
import urllib.request
from datetime import datetime, UTC
from urllib.parse import urlparse

_OMEGA_LOG = logging.getLogger(__name__)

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
    # X/TikTok/Reddit UI chrome words: never let accessibility boilerplate
    # (Post options / Grok / Impressions / Verified ...) dominate keywords.
    "post", "options", "verified", "impressions", "grok", "explain", "views",
    "unmute", "relevant", "quotes", "translated", "original", "reply",
    "not", "but", "out", "refresh", "reader", "bottom", "sheet",
    "promoted", "sponsored",
    # Generic unigrams that flatten posteriors: seen everywhere, signal nowhere.
    "model", "models", "open", "full", "work", "our", "same", "good",
    "don", "does", "did", "use", "using", "used", "thing", "things",
    "stuff", "want", "need", "very", "even", "video", "posts", "best",
    "real", "well", "still", "back", "through", "said", "says",
    "actually", "every", "better", "already", "coming", "first",
    "completely", "gif", "photos", "composer", "sun",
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

# Tightened buyer-intent triggers. Bare "$", "price", "cost", "paid" and
# "client" deliberately do NOT appear here: alone they misclassified API
# pricing ads ("$0.0269 a second") as dozens of buyer leads. A text only
# classifies MONEY_BUYER on genuine hiring/buying intent (patterns below,
# which include every phrase in this tuple plus close paraphrases such as
# "need a python scraper" / "budget $600"), or source == "deal_sniper".
_MONEY_WORDS = (
    "[hiring]", "[task]", "forhire", "for hire", "looking to hire",
    "looking for a developer", "looking for someone to", "need a developer",
    "need a scraper", "need someone to build", "hiring a ", "paying $",
    "budget is", "budget:", "freelancer needed", "dm me your rates",
)
_MONEY_BUYER_PATTERNS = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"\[hiring\]",
    r"\[task\]",
    r"\bforhire\b",
    r"\bfor\s+hire\b",
    r"\blooking\s+to\s+hire\b",
    r"\blooking\s+for\s+(?:a|an)\s+(?:\w+\s+){0,2}?(?:developer|scraper|programmer|freelancer|bot|script|automation|website|app|tool|engineer)\b",
    r"\blooking\s+for\s+someone\s+to\b",
    r"\bneed\s+someone\s+to\b",
    r"\bneeds?\s+(?:a|an)\s+(?:\w+\s+){0,2}?(?:python\s+)?(?:developer|scraper|programmer|freelancer|bot|script|automation|website|app|tool|engineer)\b",
    r"\bneed\s+a\s+developer\b",
    r"\bneed\s+a\s+scraper\b",
    r"\bhiring\s+(?:a|an|someone|somebody|freelancers?|developers?)\b",
    r"\bpaying\s+(?:up\s+to\s+)?\$\s*\d+(?:,\d{3})*(?:\.\d+)?(?!\s*(?:a\s+|per\s+|/\s*)(?:mo|month|yr|year)\b)",
    r"\bbudget\s+is\b",
    r"\bbudget\s*:",
    r"\bbudget\s*(?:\$|\d)",
    r"\bfreelancer\s+needed\b",
    r"\bdm\s+me\s+your\s+rates\b",
    r"(?m)^\s*hiring\s*:",
))
_SUBSCRIPTION_SPEND_RE = re.compile(
    r"(?i)\bpaying\s+(?:up\s+to\s+)?\$\s*\d+(?:,\d{3})*(?:\.\d+)?\s*(?:a\s+|per\s+|/\s*)(?:mo|month|yr|year|wk|week)\b"
)
_EXPLICIT_HIRING_RE = re.compile(
    r"(?i)(?:\[hiring\]|\[task\]|\bfor\s*hire\b|\blooking\s+to\s+hire\b|\bhiring\b|"
    r"\bfreelancer\b|\bdeveloper\b|\bscraper\b|\bdm\s+me\s+your\s+rates\b|\bbudget\b)"
)

# --- Social UI chrome stripping (X / TikTok / Reddit / Chrome / Share-Sheet dumps) ---
_CHROME_LINE_EXACT = {
    "post options", "explain this post with grok", "explain this",
    "impressions", "verified", "verified business", "relevant",
    "view quotes", "show original", "post your reply", "show more",
    "video", "play", "unmute", "mute", "order now", "for you",
    "following", "community", "friends", "inbox", "profile", "live",
    # Additional standalone X media/tab labels observed in live captures
    # (whole-line only, so inline uses like "image models" survive).
    "image", "quote", "boosted", "pinned", "posts", "replies", "reposts", "videos",
    # Browser / Android Share-sheet / TikTok standalone chrome lines
    "go back", "more options", "reader mode", "refresh",
    "bottom sheet", "send to", "copy link", "write a message...", "write a message",
    "facebook", "whatsapp", "status", "messenger",
    "read or add comments.", "read or add comments",
    "add or remove this from favorites.", "add or remove this from favorites",
    "promoted", "sponsored", "order online in minutes.", "order online in minutes",
}
_CHROME_LINE_PATTERNS = (
    re.compile(r"(?i)translated from \w+"),
    re.compile(r"(?i)from [a-z0-9.\-]+\.[a-z]{2,}"),
    re.compile(r"(?i)\d+(?:,\d{3})*(?:\.\d+)?[kmb]?(?:\s+(?:views|impressions|likes|reposts))?"),
    re.compile(r"(?i)[•·]\s*\d+[smhdw]"),
    re.compile(r"(?i)\d{1,2}:\d{2}\s*(?:am|pm)\s*(?:[•·]\s*|\s+\d{1,2}\s+[a-z]{3,9}(?:\s+\d{2,4})?\s+).*views?"),
    re.compile(r"@[a-z0-9_]+\s*", re.IGNORECASE),
    re.compile(r"(?i)sound:\s*original\s+sound\s*-.*"),
    re.compile(r"(?i)send\s+to\s+.*"),
    re.compile(r"(?i)go\s+back\s+more\s+options\s+reader\s+mode\s+refresh.*"),
    re.compile(r"(?i)bottom\s+sheet\b.*"),
)
# Distinctive multi-word boilerplate also removed inline (mid-line), longest
# first. Single words and "Order now" are intentionally absent here: single
# words are only stripped as whole lines (so "Video API" survives), and a
# leading "Order now ..." line must survive stripping so distill() can
# recognise and drop the pure ad event.
_CHROME_INLINE_PATTERNS = (
    re.compile(r"(?i)\bgo\s+back\s+more\s+options\s+reader\s+mode\s+refresh\b"),
    re.compile(r"(?i)\bbottom\s+sheet\s+send\s+to\b.*?\bwrite\s+a\s+message(?:\.{3})?"),
    re.compile(r"(?i)\b(?:facebook\s+whatsapp|whatsapp\s+copy\s+link)\b.*?\bwrite\s+a\s+message(?:\.{3})?"),
    re.compile(r"(?i)\bread\s+or\s+add\s+comments\.?"),
    re.compile(r"(?i)\badd\s+or\s+remove\s+this\s+from\s+favorites\.?"),
    re.compile(r"(?i)\bsound:\s*original\s+sound\s*-[^\n]*"),
    re.compile(r"(?i)\b\d{1,2}:\d{2}\s*(?:am|pm)\s+(?:[•·]\s*)?\d{1,2}\s+[a-z]{3,9}(?:\s+\d{2,4})?\s+\d+(?:,\d{3})*(?:\.\d+)?[kmb]?\s+views\b"),
    re.compile(r"(?i)\bimpressions\s+\d+(?:,\d{3})*(?:\.\d+)?[kmb]?\b"),
    re.compile(r"(?i)\bexplain\s+this\s+post\s+with\s+grok\b"),
    re.compile(r"(?i)\bexplain\s+this\b"),
    re.compile(r"(?i)\bpost\s+options\b"),
    re.compile(r"(?i)\bview\s+quotes\b"),
    re.compile(r"(?i)\bshow\s+original\b"),
    re.compile(r"(?i)\bpost\s+your\s+reply\b"),
    re.compile(r"(?i)\bshow\s+more\b"),
    re.compile(r"(?i)\bverified\s+business\b"),
    re.compile(r"(?i)\btranslated\s+from\s+\w+\b"),
    re.compile(r"(?i)\bfrom\s+[a-z0-9.\-]+\.[a-z]{2,}(?![\w\-])(?!/)"),
)

_AD_BLOCK_START_RX = re.compile(r"(?i)^(?:@starlink|promoted|sponsored)$")
_AD_CARD_BODY_RX = re.compile(
    r"(?i)(?:starlink|spacex|verified\s+business|get\s+fast,?\s+reliable\s+home\s+internet|"
    r"order\s+online\s+in\s+minutes|from\s+starlink\.com|try\s+\S+\s+for\s+free|"
    r"limited[- ]time\s+offer|shop\s+now|learn\s+more)"
)
_AD_CTA_END_RX = re.compile(r"(?i)^(?:order\s+online\s+in\s+minutes\.?|order\s+now\.?|shop\s+now\.?|learn\s+more\.?|from\s+starlink\.com)$")
_AD_INLINE_PATTERNS = (
    re.compile(r"(?is)@Starlink\b.*?Order\s+(?:online\s+in\s+minutes|now)\.?"),
    re.compile(r"(?is)\bGet\s+fast,?\s+reliable\s+home\s+internet\b.*?Order\s+(?:online\s+in\s+minutes|now)\.?"),
    re.compile(r"(?is)\b(?:Promoted|Sponsored)\b.*?\b(?:Order\s+(?:online\s+in\s+minutes|now)|Shop\s+now|Try\s+\S+\s+for\s+free)\.?"),
)


def _strip_promoted_ad_blocks(text: str) -> str:
    """Structurally de-mix promoted ad cards (e.g. @Starlink) from multi-line captures."""
    lines = str(text or "").splitlines()
    if not lines:
        return ""
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        cur = lines[i].strip()
        if _AD_BLOCK_START_RX.fullmatch(cur):
            # Look ahead up to 10 lines for an ad-card body/CTA; if found, drop the ad span.
            end = min(n, i + 10)
            window = [lines[j].strip() for j in range(i + 1, end)]
            hit_cta = None
            has_ad_body = False
            for offset, w in enumerate(window, start=1):
                if _AD_CARD_BODY_RX.search(w):
                    has_ad_body = True
                if _AD_CTA_END_RX.fullmatch(w) or "order online in minutes" in w.lower():
                    hit_cta = i + offset
                    break
            if hit_cta is not None:
                i = hit_cta + 1
                continue
            if has_ad_body:
                j = i + 1
                while j < end and (not lines[j].strip() or _AD_CARD_BODY_RX.search(lines[j].strip())):
                    j += 1
                i = j
                continue
        out.append(lines[i])
        i += 1
    joined = "\n".join(out)
    for rx in _AD_INLINE_PATTERNS:
        joined = rx.sub(" ", joined)
    return joined


def is_pure_ad(raw_text: str, cleaned_text: str | None = None) -> bool:
    """True when text is a pure promoted ad or domain-only stub with no real content."""
    raw = str(raw_text or "").strip()
    cleaned = strip_social_ui_chrome(raw) if cleaned_text is None else str(cleaned_text or "").strip()
    if not cleaned:
        return bool(raw)
    if re.match(r"(?i)^(?:order\s+now|shop\s+now|order\s+online\s+in\s+minutes|promoted|sponsored)\b", raw) or re.match(r"(?i)^(?:order\s+now|shop\s+now|order\s+online\s+in\s+minutes|promoted|sponsored)\b", cleaned):
        return True
    if re.fullmatch(r"(?:https?://)?[a-z0-9.-]+\.[a-z]{2,}/?", cleaned, re.IGNORECASE):
        return True
    if re.search(r"(?i)(?:@starlink|order\s+online\s+in\s+minutes|get\s+fast,?\s+reliable\s+home\s+internet)", raw):
        meaningful = sum(1 for ch in cleaned if ch.isalnum())
        if meaningful < 24:
            return True
    return False


def strip_social_ui_chrome(text: str) -> str:
    """Remove X/TikTok/Reddit/Chrome/Share-sheet UI-chrome lines from captured text.

    Line-based for single words / counters / headers ("Verified", "1.3K",
    "@handle", "· 2h", "3:33 AM • ... Views"), plus structural promoted-ad
    de-mixing and inline removal of distinctive multi-word boilerplate.
    Inline @handle mentions inside real sentences are preserved.
    """
    demixed = _strip_promoted_ad_blocks(str(text or ""))
    kept: list[str] = []
    for raw_line in demixed.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.lower() in _CHROME_LINE_EXACT:
            continue
        if any(p.fullmatch(line) for p in _CHROME_LINE_PATTERNS):
            continue
        for pattern in _CHROME_INLINE_PATTERNS:
            line = pattern.sub(" ", line)
        line = " ".join(line.split()).strip(" ·|-")
        if not line or re.fullmatch(r"[·•\-]+", line):
            continue
        kept.append(line)
    return "\n".join(kept).strip()
# --- Named tech/tool entity extraction (no github.com URL required) ---
# Gate 1: distinctive mixed-case / hyphenated tokens (DeerFlow, GLM-OCR,
# EverMemOS, DeckardPlayer, FFmpeg, ChatGPT, OpenClaw) anywhere in text.
_ENTITY_TOKEN_RE = re.compile(
    r"(?<![\w./@-])(?:[A-Z][A-Za-z0-9]*-[A-Z][A-Za-z0-9]*"
    r"|[A-Z][A-Za-z0-9]*[A-Z][A-Za-z0-9]*[a-z][A-Za-z0-9]*)(?![\w-])"
)
_ENTITY_MENTION_RE = re.compile(r"@([A-Z][A-Za-z0-9_]{2,})\b")
_ENTITY_VERSION_RE = re.compile(r"\b([A-Z][A-Za-z0-9]{2,})\s+\d+(?:\.\d+)+\b")
_ENTITY_VERB_RE = re.compile(
    r"\b([A-Z][a-z]{3,})\s+(?:is|lets|allows|launches|released|announces|introduces"
    r"|records|makes|turns|helps|provides|runs|works|powers|gives|adds|brings|handles|automates)\b")
_ENTITY_WORD_RE = re.compile(r"\b([A-Z][a-z]{3,})\b")
_ENTITY_EXCLUDE = {
    "post", "video", "image", "profile", "following", "community", "friends",
    "inbox", "live", "verified", "impressions", "relevant", "reply", "replies",
    "posts", "reposts", "pinned", "github", "twitter", "reddit", "youtube",
    "january", "february", "march", "april", "june", "july", "august",
    "september", "october", "november", "december", "monday", "tuesday",
    "wednesday", "thursday", "friday", "saturday", "sunday",
    "the", "this", "that", "with", "from", "when", "what", "how", "why",
    "introducing", "written", "quote", "boosted",
}


def extract_tech_entities(text: str) -> list:
    """Extract named AI/dev tool entities from (cleaned) post text.

    Catches mixed-case/hyphenated names anywhere (DeerFlow, GLM-OCR,
    EverMemOS, DeckardPlayer), @mentions of tools, versioned names
    ("FFmpeg 9.1"), tool-verb constructions ("Skydive is ..."), and
    mid-sentence capitalized names (Screenpipe, Scrapling, Mastra).
    Returns deduplicated names in first-appearance order.
    """
    cleaned = strip_social_ui_chrome(text or "")
    cleaned = re.sub(r"https?://[^\s\"'<>]+", " ", cleaned)
    found: list[tuple[int, str]] = []

    def _add(pos: int, name: str) -> None:
        name = (name or "").strip().strip(".,;:!?()[]\"'")
        if len(name) < 3 or name.lower() in _ENTITY_EXCLUDE:
            return
        found.append((pos, name))

    for m in _ENTITY_TOKEN_RE.finditer(cleaned):
        _add(m.start(), m.group(0))
    for m in _ENTITY_MENTION_RE.finditer(cleaned):
        _add(m.start(1), m.group(1))
    for m in _ENTITY_VERSION_RE.finditer(cleaned):
        _add(m.start(1), m.group(1))
    for m in _ENTITY_VERB_RE.finditer(cleaned):
        _add(m.start(1), m.group(1))
    for m in _ENTITY_WORD_RE.finditer(cleaned):
        # Mid-sentence proper names only: skip sentence/line starts so
        # ordinary capitalized sentence openers are not entities.
        prefix = cleaned[:m.start(1)].rstrip()
        if not prefix or prefix[-1] in ".!?:" or cleaned[m.start(1) - 1:m.start(1)] == "\n":
            continue
        _add(m.start(1), m.group(1))
    found.sort(key=lambda pair: pair[0])
    out: list[str] = []
    seen: set[str] = set()
    for _pos, name in found:
        key = name.lower()
        if key not in seen:
            seen.add(key)
            out.append(name)
    return out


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
    for m in re.finditer(r"github\.com/([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+)", haystack):
        tail = haystack[m.end():]
        if tail.startswith(("\u2026", "...")):
            continue
        owner, repo = m.group(1), m.group(2)
        if repo.endswith(("\u2026", ".")):
            continue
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


def _is_money_buyer(text: str, source: str = "") -> bool:
    """Genuine buyer/hiring intent only (see _MONEY_BUYER_PATTERNS).

    Bare "$" / "price" / "cost" / "paid" / "client" and subscription-spend
    complaints ("paying $100 a month for ChatGPT") never trigger on their
    own; an explicit source == "deal_sniper" always does.
    """
    if str(source or "").strip().lower() == "deal_sniper":
        return True
    body = text or ""
    if _SUBSCRIPTION_SPEND_RE.search(body) and not _EXPLICIT_HIRING_RE.search(body):
        return False
    return any(p.search(body) for p in _MONEY_BUYER_PATTERNS)


def _classify(text: str, urls: list, repos: list, arxiv_ids: list, source: str = "") -> str:
    low = (text or "").lower()
    if str(source or "").strip().lower() == "deal_sniper":
        return "MONEY_BUYER"
    if repos:
        return "REPO"
    if arxiv_ids or "arxiv" in low or "research paper" in low:
        return "PAPER"
    if _is_money_buyer(text or "", source=source):
        return "MONEY_BUYER"
    if any(w in low for w in _AI_WORDS):
        return "AI_TECH"
    if "paper" in low or "study" in low:
        return "PAPER"
    return "GENERAL"


def classify_text(text: str, source: str = "") -> str:
    body = strip_social_ui_chrome(text or "")
    urls = _extract_urls(body)
    return _classify(body, urls, _extract_github_repos(body, urls), _extract_arxiv(body, urls), source=source)


def _record_mind_outcome(source: str, package: str, url: str, ok: bool, reason: str,
                         organism_paths=None, canonical: bool = True, synthetic: bool = False) -> None:
    try:
        from omega_core.organism import record_subsystem_outcome, record_truth_outcome

        outcome = "win" if ok else "blocked"
        key = url or source or package or "unknown"
        record_subsystem_outcome(
            "mind_mirror", key, outcome, metric=0 if ok else 1,
            question=source, scope=package, paths=organism_paths, synthetic=synthetic,
        )
        if canonical and url:
            record_truth_outcome(source=url, outcome=outcome, metric=0 if ok else 1,
                                 paths=organism_paths, synthetic=synthetic)
    except Exception as _exc:
        _OMEGA_LOG.debug("organism mind outcome suppressed: %s", type(_exc).__name__)


def ingest_event(source: str, package: str, text: str, url: str = "", dwell_ms: int = 5000,
                 action: str = "dwell", is_password: bool = False, organism_paths=None,
                 synthetic: bool = False) -> dict:
    """Validate, dedup, classify and append one sanitized event. Returns accepted/reason."""
    pkg = (package or "").lower()
    src = (source or "").lower()
    _explicit_reject = str(action or "").lower() in ("reject", "dismiss", "dismissed", "rejected")
    # Store only chrome-cleaned text (distill() re-cleans historical events).
    body = strip_social_ui_chrome((text or "").strip())

    def reject(reason: str) -> dict:
        _record_mind_outcome(
            src, pkg, url, False, reason, organism_paths,
            canonical=_explicit_reject, synthetic=synthetic,
        )
        return {"ok": False, "accepted": False, "reason": reason}

    if is_password:
        return reject("password_field")
    if is_blocked_package(pkg):
        return reject("blocked_package")
    if src == "scroll" and pkg not in ALLOWLIST_PACKAGES:
        return reject("package_not_allowlisted")
    if is_pure_ad(text or "", body):
        return reject("pure_ad")
    if len(body) < 15:
        return reject("too_short")
    dwell = int(dwell_ms)
    if src == "scroll" and not _explicit_reject and pkg not in (
            "com.twitter.android", "com.zhiliaoapp.musically", "com.ss.android.ugc.trill"):
        # X/TikTok feed captures settle instantly on-device (350ms, user choice 2026-12-15).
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
        prev_clean_hash = _text_hash(strip_social_ui_chrome(str(prev.get("text", ""))))
        if prev_hash == text_hash or prev_clean_hash == text_hash:
            return reject("duplicate")

    urls = _extract_urls(body)
    if url and url not in urls:
        urls.insert(0, url)
    repos = _extract_github_repos(body, urls)
    arxiv_ids = _extract_arxiv(body, urls)
    signal = _classify(body, urls, repos, arxiv_ids, source=src)
    tech_entities = extract_tech_entities(body)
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
        "tech_entities": tech_entities,
        "entities": tech_entities,
        "dwell_ms": dwell,
        "action": action,
        "signal": signal,
        "classification": signal,
        "kind": signal,
        "text_hash": text_hash,
        "hash": text_hash,
    }
    _append_jsonl(events_path(), event)
    _record_mind_outcome(
        src, pkg, url or (urls[0] if urls else ""), not _explicit_reject,
        "rejected" if _explicit_reject else "accepted", organism_paths, synthetic=synthetic,
    )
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


def _str_list(value) -> list:
    """Normalize a scalar-or-list event field to a list of strings."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if v]
    return [str(value)]


def _event_topics(ev: dict) -> list:
    """Rich per-event topics in priority order: normalized tech entities,
    github repos, arxiv IDs, recognized multi-word AI/systems concepts,
    then non-stopword domain nouns (len >= 4)."""
    topics: list = []

    def _add(topic) -> None:
        topic = str(topic or "").strip()
        if topic and topic not in topics:
            topics.append(topic)

    text = str(ev.get("text") or "") if isinstance(ev, dict) else ""
    urls: list = []
    if isinstance(ev, dict):
        for u in _str_list(ev.get("urls")):
            if u not in urls:
                urls.append(u)
        if ev.get("url") and str(ev["url"]) not in urls:
            urls.append(str(ev["url"]))
    # 1. normalized tech entities: stored field first, then live extraction.
    entities: list = []
    if isinstance(ev, dict):
        for key in ("tech_entities", "entities"):
            for ent in _str_list(ev.get(key)):
                if ent not in entities:
                    entities.append(ent)
    for ent in extract_tech_entities(text):
        if ent not in entities:
            entities.append(ent)
    for ent in entities:
        normalized = str(ent).strip().lower()
        if normalized:
            _add(normalized)
    # 2. github repos (stored field + live extraction from text/urls).
    repos: list = []
    if isinstance(ev, dict):
        for r in _str_list(ev.get("github_repos")):
            if r not in repos:
                repos.append(r)
        single_repo = str(ev.get("repo") or "")
        if re.fullmatch(r"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+", single_repo) and single_repo not in repos:
            repos.append(single_repo)
    for r in _extract_github_repos(text, urls):
        if r not in repos:
            repos.append(r)
    for r in repos:
        _add(r)
    # 3. arxiv ids as arxiv:<id>.
    arxiv_ids: list = []
    if isinstance(ev, dict):
        for a in _str_list(ev.get("arxiv_ids")) + _str_list(ev.get("arxiv_id")):
            aid = str(a)
            if aid.lower().startswith("arxiv:"):
                aid = aid.split(":", 1)[1]
            if aid and aid not in arxiv_ids:
                arxiv_ids.append(aid)
    for a in _extract_arxiv(text, urls):
        if a not in arxiv_ids:
            arxiv_ids.append(a)
    for a in arxiv_ids:
        _add(f"arxiv:{a}")
    # 4. recognized multi-word AI/systems concepts.
    low = text.lower()
    words = set(re.findall(r"[a-z][a-z0-9_]*", low))

    def _phrase(first: str, second: str) -> bool:
        return bool(re.search(rf"{re.escape(first)}[\s\-_]+{re.escape(second)}\b", low))

    if "jepa" in words and "world" in words:
        _add("jepa_world_model")
    if "meta" in words and "harness" in words:
        _add("meta_harness")
    if "kv_cache" in low or _phrase("kv", "cache"):
        _add("kv_cache")
    if "persistent_mode" in low or _phrase("persistent", "mode"):
        _add("persistent_mode")
    if "decision_2" in low or _phrase("decision", "2"):
        _add("decision_2")
    if "feral_sandbox" in low or _phrase("feral", "sandbox"):
        _add("feral_sandbox")
    if "red_queen" in low or _phrase("red", "queen"):
        _add("red_queen")
    if "mutation_testing" in low or _phrase("mutation", "testing"):
        _add("mutation_testing")
    # 5. fallback: non-stopword domain nouns.
    for word in re.findall(r"[a-z][a-z0-9_]{3,}", low):
        if len(word) >= 4 and word not in _STOPWORDS:
            _add(word)
    return topics


def xray_claims(events: list) -> list[dict]:
    """Classify recent claim-bearing events as PRIMARY_BACKED or hype risk.

    An event qualifies when it carries a github repo / arxiv ID, a hype
    signal, or a loose "completely solved" / "100x" claim. PRIMARY_BACKED
    requires a repo/arxiv link and at most one hype signal; anything else
    that qualifies is UNVERIFIED_HYPE_RISK. Returns at most 5 items.

    Tech/paper claims only: pure social banter ("Wanna spot a programmer
    LARPer...", jokes, memes, one-liners without a repo/arxiv/link/claim
    verb) are skipped — they pollute the X-Ray with noise.
    """
    items: list[dict] = []
    BANTER_RX = re.compile(r"(?i)(wanna spot|larper|holy shit|lmfao|lmao|\blol\b|\bjoke\b|bro no|it's meh|meh\.|nof all)")
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        text = str(ev.get("text") or "")
        urls: list = []
        for u in _str_list(ev.get("urls")):
            if u not in urls:
                urls.append(u)
        if ev.get("url") and str(ev["url"]) not in urls:
            urls.append(str(ev["url"]))
        repos = _str_list(ev.get("github_repos"))
        single_repo = str(ev.get("repo") or "")
        if re.fullmatch(r"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+", single_repo) and single_repo not in repos:
            repos.append(single_repo)
        for r in _extract_github_repos(text, urls):
            if r not in repos:
                repos.append(r)
        arxiv_ids = _str_list(ev.get("arxiv_ids")) + _str_list(ev.get("arxiv_id"))
        for a in _extract_arxiv(text, urls):
            if a not in arxiv_ids:
                arxiv_ids.append(a)
        orig_signals = hype_signals(text)
        signals = list(orig_signals)
        low = text.lower()
        loose_claim = ("completely solved" in low) or ("100x" in low)
        if "completely solved" in low and "completely solved" not in signals:
            signals.append("completely solved")
        if "100x" in low and "100x" not in signals:
            signals.append("100x")
        has_primary = bool(repos or arxiv_ids)
        # Joke/banter posts without technical claims/repos/arxiv never enter X-Ray.
        if BANTER_RX.search(text) and not has_primary and not loose_claim:
            continue
        if not (has_primary or orig_signals or loose_claim):
            continue
        if has_primary and len(orig_signals) <= 1:
            verdict = "PRIMARY_BACKED"
        elif orig_signals or loose_claim:
            verdict = "UNVERIFIED_HYPE_RISK"
        else:
            continue
        summary = " ".join(text.split())[:140]
        if not summary:
            summary = repos[0] if repos else (f"arxiv:{arxiv_ids[0]}" if arxiv_ids else "")
        items.append({"summary": summary, "verdict": verdict, "hype_signals": signals[:10]})
        if len(items) >= 5:
            break
    return items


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


_TOPIC_DAMPING = 0.25
def _topic_posteriors(events: list, keyword_weights: dict) -> tuple[dict, list]:
    """Smooth log1p-evidence topic posteriors with an explicit H_other tail.

    Positive evidence per topic is sum(log(LR)) over its events, dampened via
    math.log1p(sum_pos) - math.log1p(sum_neg) and tempered (0.6) before
    softmax normalization with H_other at zero-evidence prior mass. Frequent
    obsessions separate sub-linearly above 1-off words without collapsing
    to 1.00 (no hard per-topic event cap).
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
    pos_sum: dict[str, float] = {t: 0.0 for t in topics}
    neg_sum: dict[str, float] = {t: 0.0 for t in topics}
    for ev in events:
        if not isinstance(ev, dict):
            continue
        lr = _event_likelihood_ratio(ev)
        if lr == 1.0:
            continue
        ev_words = set(re.findall(r"[a-z][a-z0-9_]{2,}", str(ev.get("text") or "").lower())) - set(_STOPWORDS)
        present = (set(_event_topics(ev)) | ev_words) & topic_set
        if not present:
            continue
        if lr > 1.0:
            _w = math.log(lr)
            for t in present:
                pos_sum[t] += _w
        else:
            _w = -math.log(lr)
            for t in present:
                neg_sum[t] += _w
    log_w: dict[str, float] = {}
    for t in topics:
        evidence = math.log1p(pos_sum[t]) - math.log1p(neg_sum[t])
        log_w[t] = 0.6 * evidence
    peak = max(log_w.values()) if log_w else 0.0
    weights = {t: math.exp(v - peak) for t, v in log_w.items()}
    weights["H_other"] = math.exp(0.0 - peak)
    total = sum(weights.values()) or 1.0
    ordered = sorted(weights.items(), key=lambda kv: kv[1], reverse=True)
    rounded = {str(k): round(float(v) / total, 6) for k, v in ordered}
    if rounded:
        top_key = next(iter(rounded))
        rounded[top_key] = round(rounded[top_key] + (1.0 - sum(rounded.values())), 6)
    return rounded, rejected


def _cleaned_event(ev: dict):
    """Chrome-cleaned, reclassified copy of a stored event (None = drop).

    Pure ad events and domain-only stubs are dropped cleanly.
    """
    if not isinstance(ev, dict):
        return None
    raw_text = str(ev.get("text") or "")
    text = strip_social_ui_chrome(raw_text)
    if len(text) < 20 or is_pure_ad(raw_text, text):
        return None
    out = dict(ev)
    out["text"] = text
    urls = _extract_urls(text)
    for u in (ev.get("urls") or ([ev["url"]] if ev.get("url") else [])):
        if u and str(u) not in urls:
            urls.append(str(u))
    if ev.get("url") and str(ev["url"]) not in urls:
        urls.append(str(ev["url"]))
    repos = _extract_github_repos(text, urls)
    for r in ev.get("github_repos") or []:
        if r and r not in repos:
            repos.append(r)
    arxiv_ids = _extract_arxiv(text, urls)
    for a in ev.get("arxiv_ids") or []:
        if a and a not in arxiv_ids:
            arxiv_ids.append(a)
    out["urls"] = urls
    out["github_repos"] = repos
    out["arxiv_ids"] = arxiv_ids
    signal = _classify(text, urls, repos, arxiv_ids, source=str(ev.get("source") or ""))
    out["signal"] = signal
    out["classification"] = signal
    out["kind"] = signal
    entities = extract_tech_entities(text)
    out["tech_entities"] = entities
    out["entities"] = entities
    return out


def _word_set(text: str) -> set:
    return set(re.findall(r"[a-z0-9_]{2,}", str(text or "").lower()))


def _event_ts(ev: dict) -> float:
    try:
        return float(ev.get("ts") or ev.get("created_ts") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _merge_near_duplicates(events: list) -> list:
    """Merge scroll-frame near-duplicates within 60s (Jaccard >= 0.60).

    Dwell accumulates (capped at 45000ms) and the longer cleaned text wins,
    so the same Skydive tweet scrolled 10px at a time counts once.
    """
    merged: list[dict] = []
    for ev in sorted((e for e in events if isinstance(e, dict)), key=_event_ts):
        ev_words = _word_set(str(ev.get("text") or ""))
        target = None
        if ev_words:
            ev_ts = _event_ts(ev)
            for cand in reversed(merged):
                if abs(ev_ts - _event_ts(cand)) > 60:
                    continue
                cand_words = _word_set(str(cand.get("text") or ""))
                union = ev_words | cand_words
                if union and len(ev_words & cand_words) / len(union) >= 0.60:
                    target = cand
                    break
        if target is None:
            merged.append(dict(ev))
            continue
        try:
            dwell_sum = float(target.get("dwell_ms") or 0) + float(ev.get("dwell_ms") or 0)
        except (TypeError, ValueError):
            dwell_sum = 0.0
        target["dwell_ms"] = int(min(45000, dwell_sum))
        for key in ("urls", "github_repos", "arxiv_ids", "tech_entities", "entities"):
            combined = list(target.get(key) or [])
            for item in ev.get(key) or []:
                if item not in combined:
                    combined.append(item)
            target[key] = combined
        if len(str(ev.get("text") or "")) > len(str(target.get("text") or "")):
            for key in ("text", "source", "package", "action", "url"):
                if ev.get(key) is not None:
                    target[key] = ev[key]
        target["_merged_duplicates"] = int(target.get("_merged_duplicates") or 0) + 1
        target["merged_duplicates"] = target["_merged_duplicates"]
        signal = _classify(str(target.get("text") or ""), target.get("urls") or [],
                           target.get("github_repos") or [], target.get("arxiv_ids") or [],
                           source=str(target.get("source") or ""))
        target["signal"] = signal
        target["classification"] = signal
        target["kind"] = signal
    return merged


def _recent_priority(ev: dict) -> str:
    """🔴 high-dwell / repo / buyer, else 🟡 AI/tech insight."""
    try:
        dwell = float(ev.get("dwell_ms") or 0)
    except (TypeError, ValueError):
        dwell = 0.0
    if ev.get("signal") in ("REPO", "MONEY_BUYER") or dwell >= 6000:
        return "🔴"
    return "🟡"


def _format_ts_utc(ts) -> str:
    try:
        return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return datetime.now(UTC).strftime("%Y-%m-%d %H:%M")


def _predicted_next_moves(repos: list, money_signals: list, obsessions: list, top_focus: list, entities: list | None = None) -> list:
    """Concrete inferred next actions from recent repos, buyer signals, top obsessions."""
    candidates: list[str] = []
    if repos:
        candidates.append(f"Scout & sandbox {repos[0]} on arm64: run its tests and X-Ray its README claims")
    if money_signals:
        candidates.append(f"Build a 48h proof for the buyer signal: {money_signals[0][:90]}")
    if obsessions:
        candidates.append(f"Prototype one reusable pattern from top obsession '{obsessions[0]}' and measure it")
    if entities:
        candidates.append(f"Resolve & scout top spotted tool '{entities[0]}' on GitHub and X-Ray its README claims")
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


def distill(max_chars: int = 1400, use_llm: bool = False, organism_paths=None) -> dict:
    """Decay-weight recent events into taste_graph.json + MIND_MODEL.md (<= max_chars).

    Bayesian Interest Posteriors use likelihood ratios 3.2 (dwell >=6s or
    clipboard copy), 1.8 (dwell 4..6s) and 0.35 (explicit reject/dismiss),
    normalized with H_other (via bayesian_engine when available, else
    log-sum-exp). ``use_llm=True`` optionally refines via $0 free_compute;
    the deterministic synthesis always runs cleanly on its own.
    """
    max_chars = max(50, int(max_chars))
    raw_events = _read_jsonl(events_path())
    now = time.time()
    # Clean historical events too (raw records in events.jsonl are untouched):
    # strip UI chrome, drop pure ads, reclassify with the tightened rules,
    # then merge near-duplicate scroll frames within 60s.
    cleaned_events = [c for c in (_cleaned_event(ev) for ev in raw_events) if c is not None]
    events = _merge_near_duplicates(cleaned_events)
    all_urls = sorted({
        str(url)
        for ev in events if isinstance(ev, dict)
        for url in (ev.get("urls") or ([ev.get("url")] if ev.get("url") else []))
        if str(url)
    })
    try:
        from omega_core.organism import source_priors_for

        source_priors = source_priors_for(all_urls, paths=organism_paths)
    except Exception:
        source_priors = {}
    weighted = []
    for ev in events:
        if isinstance(ev, dict):
            urls = ev.get("urls") or ([ev.get("url")] if ev.get("url") else [])
            observed = [source_priors.get(str(url)) for url in urls if source_priors.get(str(url), {}).get("source") != "default"]
            prior_factor = min((float(prior.get("utility") or 0.5) for prior in observed if prior), default=1.0) / 0.5 if observed else 1.0
            weighted.append((_event_weight(ev, now) * max(0.05, prior_factor), ev))
    weighted.sort(key=lambda pair: pair[0], reverse=True)

    keyword_weights: dict[str, float] = {}
    domains: dict[str, float] = {}
    repos: list[str] = []
    money_signals: list[str] = []
    entity_weights: dict[str, float] = {}
    entity_seen_order: list[str] = []
    for weight, ev in weighted:
        text = str(ev.get("text") or "")
        _raw_words = set()
        # Per-event normalization: this event's signal weight is shared across
        # its words so a 439-event corpus cannot let filler words out-mass rare
        # high-signal topics. Each word gets weight/len(words) once per event.
        words = [w for w in re.findall(r"[a-z][a-z0-9_]{2,}", text.lower()) if w not in _STOPWORDS]
        share = weight / max(1, len(words))
        for word in words:
            _raw_words.add(word)
            keyword_weights[word] = keyword_weights.get(word, 0.0) + share
        # Enriched topics (entities/repos/arxiv/concepts) join the same
        # weighting so posteriors can actually carry them; plain words
        # already counted above are not double-counted.
        topic_share = weight / max(1, len(set(_event_topics(ev)) or [1]))
        for _topic in _event_topics(ev):
            if _topic not in _raw_words:
                keyword_weights[_topic] = keyword_weights.get(_topic, 0.0) + topic_share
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
        for entity in ev.get("tech_entities") or extract_tech_entities(text):
            if entity not in entity_seen_order:
                entity_seen_order.append(entity)
            entity_weights[entity] = entity_weights.get(entity, 0.0) + float(weight)

    entities_spotted = sorted(
        entity_seen_order,
        key=lambda e: (-entity_weights.get(e, 0.0), entity_seen_order.index(e)),
    )[:30]
    top_keywords = [w for w, _ in sorted(keyword_weights.items(), key=lambda kv: kv[1], reverse=True)[:14]]
    recent = []
    for _weight, ev in weighted[:6]:
        snippet = " ".join(str(ev.get("text") or "").split())[:140]
        if snippet:
            ts_value = _event_ts(ev) or now
            stamp = _format_ts_utc(ts_value)
            recent.append({"text": snippet, "signal": ev.get("signal", "GENERAL"),
                           "dwell_ms": ev.get("dwell_ms", 0), "weight": round(float(_weight), 3),
                           "ts": ts_value, "timestamp": stamp, "date": stamp,
                           "priority": _recent_priority(ev)})

    topic_posteriors, rejected_topics = _topic_posteriors(events, keyword_weights)
    obsessions = [t for t in topic_posteriors if t != "H_other"][:3]
    predicted_moves = _predicted_next_moves(repos, money_signals, obsessions, top_keywords, entities=entities_spotted)
    claim_xray = xray_claims(events)

    taste = {
        "generated_ts": now,
        "event_count": len(events),
        "raw_event_count": len(raw_events),
        "merged_duplicates": int(sum(int(ev.get("merged_duplicates") or 0) for ev in events if isinstance(ev, dict))),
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
        "entities_spotted": entities_spotted,
        "entities": entities_spotted,
        "repos_tools_spotted": list(repos) + [e for e in entities_spotted if e not in repos],
        "money_signals": money_signals[:8],
        "recent_high_signal": recent,
        "claim_xray": claim_xray,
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

    def _assemble(n_repos: int, n_recent: int, n_money: int, n_entities: int = 3, n_xray: int = 5) -> str:
        focus_line = ", ".join(top_keywords[:10]) if top_keywords else "no strong signals yet — keep scrolling with intent"
        _interest_entries = [
            f"{t} {round(float(p), 3):g}"
            for t, p in topic_posteriors.items()
            if t != "H_other" and float(p) > 0
        ]
        interests_line = "no strong signals yet"
        _joined = ""
        for _entry in _interest_entries:
            _candidate = _entry if not _joined else f"{_joined}, {_entry}"
            if len(_candidate) > 240:
                break
            _joined = _candidate
        if _joined:
            interests_line = _joined
        obs_line = ", ".join(obsessions) if obsessions else "none yet"
        rej_line = ", ".join(rejected_topics[:5]) if rejected_topics else "none yet"
        spotted = list(repos[:n_repos]) + [e for e in entities_spotted[:n_entities] if e not in repos[:n_repos]]
        repo_lines = "\n".join(f"- {r}" for r in spotted) or "- none spotted yet"
        move_lines = "\n".join(f"{i}. {m}" for i, m in enumerate(predicted_moves, 1))
        recent_lines = "\n".join(
            f"- {r.get('priority', '🟡')} {r.get('timestamp', _format_ts_utc(r.get('ts') or now))} UTC [{r['signal']}] {r['text'][:110]}"
            for r in recent[:n_recent]
        )
        if not recent_lines.strip():
            recent_lines = "- none yet"
        money_lines = "\n".join(f"- {m[:160]}" for m in money_signals[:n_money])
        if not money_lines.strip():
            money_lines = "- none yet"
        xray_block = ""
        if claim_xray and n_xray > 0:
            xray_lines = []
            for item in claim_xray[:n_xray]:
                sig = item.get("hype_signals") or []
                sig_txt = f" (hype: {', '.join(str(s) for s in sig[:3])})" if sig else ""
                xray_lines.append(f"- [{item.get('verdict')}] {str(item.get('summary') or '')[:110]}{sig_txt}")
            xray_block = "## Claim & World-State X-Ray\n" + "\n".join(xray_lines) + "\n"
        return (
            "# Mind Model\n"
            "Part of [[OMEGA-APEX]] — generated by mind_mirror.py from X/Chrome/clipboard signals.\n"
            "## Top Interests (Bayesian Posterior)\n"
            f"{interests_line}\n"
            f"Top Focus: {focus_line}\n"
            "## Active Obsessions & Rejections\n"
            f"Obsessions: {obs_line}\n"
            f"Rejections: {rej_line}\n"
            "## Repos/Tools Spotted\n"
            f"{repo_lines}\n"
            "## Predicted Next 3 Moves\n"
            f"{move_lines}\n"
            "## Recent High-Dwell Signals\n"
            f"{recent_lines}\n"
            f"Money signals: {money_lines}\n"
            "## Auto-Scout Ready\n"
            f"{len(repos)} repo(s) tracked for scout_github_repo; {len(money_signals)} money signal(s) for deal_sniper; {len(entities_spotted)} tool entit(ies) spotted.\n"
            f"{xray_block}"
        )

    model = _assemble(5, 4, 3, 3, 5)
    if len(model) > max_chars:
        model = _assemble(3, 2, 2, 2, 3)
    if len(model) > max_chars:
        model = _assemble(2, 1, 1, 1, 2)
    if len(model) > max_chars:
        model = _assemble(1, 0, 0, 1, 1)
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
        "raw_event_count": len(raw_events),
        "merged_duplicates": taste["merged_duplicates"],
        "top_focus": top_keywords[:8],
        "repos": repos,
        "entities_spotted": entities_spotted,
        "entities": entities_spotted,
        "claim_xray": claim_xray,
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


def scout_github_repo(repo_slug: str, offline: bool = False, organism_paths=None) -> dict:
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
        _record_mind_outcome("github", "", f"https://github.com/{slug}", False, "invalid_slug", organism_paths)
        return card

    def unverified(reason: str) -> dict:
        c = {"ok": False, "repo": slug, "verdict": "UNVERIFIED_OFFLINE", "reason": reason, "ts": now,
             "created_ts": now, "stars": None, "language": None, "license": None, "description": "",
             "pushed_at": None, "url": f"https://github.com/{slug}",
             "readme_fetched": False, "readme_chars": 0, "hype_score": 0, "hype_hits": [],
             "claims_count": 0, "arm64_viable": False, "viability_blockers": [reason],
             "sandbox_recommended": False}
        c["summary"] = f"{slug}: UNVERIFIED_OFFLINE ({reason})"
        _record_mind_outcome("github", "", f"https://github.com/{slug}", False, reason, organism_paths)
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
    _record_mind_outcome(
        "github", "", str(card.get("url") or f"https://github.com/{slug}"),
        not bool(audit.get("high_severity")), str(verdict), organism_paths,
    )
    _append_jsonl(scout_cards_path(), card)
    return card


def _resolve_entity_on_github(entity: str) -> tuple[str, int]:
    """GitHub search for a named tool entity (timeout=5s, soft fallback).

    Returns (owner/repo slug, stars); ("", 0) on any failure / no match.
    """
    query = urllib.parse.quote(str(entity or "").strip())
    if not query:
        return "", 0
    url = f"https://api.github.com/search/repositories?q={query}&sort=stars&per_page=1"
    req = urllib.request.Request(url, headers={"User-Agent": "OmegaMindMirror/1.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return "", 0
    if not isinstance(payload, dict):
        return "", 0
    items = payload.get("items") if isinstance(payload.get("items"), list) else []
    item = items[0] if items else (payload if payload.get("full_name") else {})
    if not isinstance(item, dict):
        return "", 0
    slug = _clean_repo_slug(str(item.get("full_name") or ""))
    try:
        stars = int(item.get("stargazers_count") or 0)
    except (TypeError, ValueError):
        stars = 0
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+", slug or ""):
        return "", stars
    return slug, stars


def _pending_entities(events: list, taste: dict) -> list:
    """Un-scouted named-tool entities: taste_graph order first, then events."""
    ordered: list[str] = []

    def _push(name) -> None:
        name = str(name or "").strip()
        if name and name.lower() not in {e.lower() for e in ordered}:
            ordered.append(name)

    if isinstance(taste, dict):
        for entity in taste.get("entities_spotted") or taste.get("entities") or []:
            _push(entity if isinstance(entity, str) else (entity.get("name") if isinstance(entity, dict) else ""))
    counts: dict[str, int] = {}
    first_seen: list[str] = []
    for ev in reversed(events):
        cleaned = _cleaned_event(ev)
        if cleaned is None:
            continue
        names = cleaned.get("tech_entities") or cleaned.get("entities") or extract_tech_entities(str(cleaned.get("text") or ""))
        for name in names or []:
            if name not in first_seen:
                first_seen.append(str(name))
            counts[str(name)] = counts.get(str(name), 0) + 1
    for name in sorted(first_seen, key=lambda n: -counts.get(n, 0)):
        _push(name)
    return ordered


def scout_pending(limit: int = 3, offline: bool = False, organism_paths=None) -> dict:
    """Scout recent un-scouted repos, then resolve named tool entities.

    Explicit owner/repo slugs come first (events + taste graph). When
    fewer than ``limit`` explicit repos exist and ``offline=False``, top
    un-scouted ``entities_spotted`` are resolved via GitHub search
    (per_page=1, timeout=5s, soft fallback) and scouted when the match
    has >= 50 stars.
    """
    limit = max(0, int(limit))
    cards_existing = _read_jsonl(scout_cards_path())
    scouted = {str(c.get("repo")) for c in cards_existing if isinstance(c, dict) and c.get("ok") and c.get("repo")}
    raw_events = _read_jsonl(events_path())
    events = [c for c in (_cleaned_event(ev) for ev in raw_events) if c is not None]
    wanted: list[str] = []
    for ev in reversed(events):
        ev_repos = list(ev.get("github_repos") or [])
        for repo in _extract_github_repos(str(ev.get("text") or ""), list(ev.get("urls") or [])):
            if repo not in ev_repos:
                ev_repos.append(repo)
        if ev.get("signal") not in ("REPO", "MONEY_BUYER") and not ev_repos:
            continue
        for repo in ev_repos:
            if repo not in scouted and repo not in wanted:
                wanted.append(repo)
    taste = _read_json(taste_graph_path(), {})
    if isinstance(taste, dict):
        for repo in taste.get("repos") or taste.get("github_repos") or []:
            if repo not in scouted and repo not in wanted:
                wanted.append(str(repo))
    try:
        from omega_core.organism import source_priors_for

        repo_urls = [f"https://github.com/{repo}" for repo in wanted]
        repo_priors = source_priors_for(repo_urls, paths=organism_paths)
        wanted.sort(
            key=lambda repo: float((repo_priors.get(f"https://github.com/{repo}") or {}).get("utility") or 0.5),
            reverse=True,
        )
    except Exception:
        pass
    created = []
    for repo in wanted[:limit]:
        created.append(scout_github_repo(repo, offline=offline, organism_paths=organism_paths))
    entities_tried: list[str] = []
    entities_resolved: list[str] = []
    if not offline and len(created) < limit:
        scouted_names = {part.lower() for slug in scouted for part in str(slug).split("/") if part}
        scouted_names |= {part.lower() for slug in wanted for part in str(slug).split("/") if part}
        attempts = 0
        max_attempts = max(6, limit * 3)
        for entity in _pending_entities(events, taste if isinstance(taste, dict) else {}):
            if len(created) >= limit or attempts >= max_attempts:
                break
            if entity.lower() in scouted_names:
                continue
            attempts += 1
            entities_tried.append(entity)
            slug, stars = _resolve_entity_on_github(entity)
            if not slug or stars < 50 or slug in scouted or slug in wanted:
                continue
            entities_resolved.append(slug)
            created.append(scout_github_repo(slug, offline=False, organism_paths=organism_paths))
            scouted.add(slug)
    return {"ok": True, "cards_created": len(created), "created": created, "cards": created,
            "repos": [c.get("repo") for c in created], "limit": limit, "offline": bool(offline),
            "entities_tried": entities_tried, "entities_resolved": entities_resolved}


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
