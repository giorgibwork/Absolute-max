#!/usr/bin/env python3
"""observational_memory — Mastra/EverOS-style 3-date observational memory.

Stdlib-only (+ sqlite3 FTS5). Works standalone in both ai.antigem and
ai.antidev: the singularity root resolves from OMEGA_SHARED_ROOT, then
OMEGA_QUEUE, then the shared sdcard root, then ~/.antigem/omega. All state
lives under <root>/om/ (OBSERVATIONS.md append-only log, raw_buffer.jsonl,
SUPERSEDED_LEDGER.jsonl, om_raw_fts.db, meta.json).

OBSERVATIONS.md starts with '# Observational Memory\\nPart of [[OMEGA-APEX]]\\n'
so Obsidian never flags it as an orphan, and observe() only ever appends at
the end of the file so the prefix bytes stay stable for KV-cache hits.
"""
from __future__ import annotations

import logging
import argparse
import contextlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
from datetime import date, datetime, timedelta

_OMEGA_LOG = logging.getLogger(__name__)

OBS_HEADER = "# Observational Memory\nPart of [[OMEGA-APEX]]\n"
FREE_POOL = ["opencode/muse-ember-1.1-free", "opencode/deepseek-v4.1-flash-free"]

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MONTH_RX = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sept?\.?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_ISO_RX = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_IN_N_RX = re.compile(
    r"\bin\s+(\d+)\s+(day|days|week|weeks|month|months)\b", re.IGNORECASE
)
_DAY_MONTH_YY_RX = re.compile(
    r"\b(\d{1,2})\s+" + _MONTH_RX + r"\s+(\d{2}|\d{4})\b",
    re.IGNORECASE,
)
_MONTH_DAY_RX = re.compile(
    _MONTH_RX + r"\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s|,?\s*(20\d{2}))?",
    re.IGNORECASE,
)
_ASSIGN_RX = re.compile(
    r"([a-z][a-z0-9 _/-]{1,40}?)\s*(?:is|=|:)\s*([^\s,;]+)", re.IGNORECASE
)

_SECRET_RES = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"ghp_[A-Za-z0-9]{8,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{8,}"),
    re.compile(r"AIza[A-Za-z0-9_-]{10,}"),
    re.compile(r"Bearer\s+\S+", re.IGNORECASE),
    re.compile(r"(password|passwd|pwd|api[_-]?key|secret|token)\s*=\s*\S+", re.IGNORECASE),
)

_RED_RX = re.compile(
    r"\b(deadline|due by|decided|decision|hard rule|constraint|must never|never do|"
    r"money|gel|invoice|paid|deal|blocker|blocked|bug|crash|broken|outage|"
    r"primary model|goal|identity|remember: don't|do not|must)\b",
    re.IGNORECASE,
)
_YELLOW_RX = re.compile(
    r"\b(code|coding|build|refactor|python|repo|github|tool|cli|prefer|likes|"
    r"hypothesis|maybe|probably|experiment|prototype|library|framework)\b",
    re.IGNORECASE,
)
_STOP = {
    "the", "and", "for", "with", "this", "that", "from", "have", "about",
    "just", "make", "need", "want", "will", "should", "then", "than",
}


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


def _root(root: str | None = None) -> str:
    return os.path.abspath(str(root)) if root else singularity_root()


def om_dir(root: str | None = None) -> str:
    return os.path.join(_root(root), "om")


def _paths(root: str | None = None) -> dict[str, str]:
    base = om_dir(root)
    return {
        "dir": base,
        "observations": os.path.join(base, "OBSERVATIONS.md"),
        "raw_buffer": os.path.join(base, "raw_buffer.jsonl"),
        "ledger": os.path.join(base, "SUPERSEDED_LEDGER.jsonl"),
        "db": os.path.join(base, "om_raw_fts.db"),
        "meta": os.path.join(base, "meta.json"),
    }


def scrub_secrets(text: str) -> str:
    out = str(text or "")
    for rx in _SECRET_RES:
        out = rx.sub("[REDACTED]", out)
        # Bearer/password replacements keep the label readable.
    out = re.sub(r"\[REDACTED\]\s+\S*?(sk-|ghp_|github_pat_|AIza)", "[REDACTED]", out)
    return out


# Public alias used by tests / callers.
redact_secrets = scrub_secrets

_UI_CHROME_RXS = (
    re.compile(r"(?is)@Starlink\b.*?Order\s+(?:online\s+in\s+minutes|now)\.?"),
    re.compile(r"(?is)\bGet\s+fast,?\s+reliable\s+home\s+internet\b.*?Order\s+(?:online\s+in\s+minutes|now)\.?"),
    re.compile(r"(?i)You must be signed in to change notification settings"),
    re.compile(r"(?i)You must be signed in to fork a repository"),
    re.compile(r"(?i)Star\s*\(\d+\)"),
    re.compile(r"(?i)\bFork\s+Star\s+About\b"),
    re.compile(r"(?i)No description, website, or topics provided\."),
    re.compile(r"(?i)Resources\s+Readme"),
    re.compile(r"(?i)Cite this repository"),
    re.compile(r"(?i)Custom properties"),
    re.compile(r"(?i)\b\d+\s+forks?\s+watching\b"),
    re.compile(r"(?i)Stars\s+Watchers\s+Forks"),
    re.compile(r"(?i)Report repository"),
    re.compile(r"(?i)Latest commit"),
    re.compile(r"(?i)\bGo\s+back\s+More\s+options\s+Reader\s+mode\s+Refresh\b"),
    re.compile(r"(?i)\bBottom\s+sheet\s+Send\s+to\b.*?\bWrite\s+a\s+message(?:\.{3})?"),
    re.compile(r"(?i)\b(?:Facebook\s+WhatsApp|WhatsApp\s+Copy\s+link)\b.*?\bWrite\s+a\s+message(?:\.{3})?"),
    re.compile(r"(?i)\bRead\s+or\s+add\s+comments\.?"),
    re.compile(r"(?i)\bAdd\s+or\s+remove\s+this\s+from\s+favorites\.?"),
    re.compile(r"(?i)\bSound:\s*original\s+sound\s*-[^\n]*"),
    re.compile(r"(?i)\bOrder\s+online\s+in\s+minutes\.?"),
    re.compile(r"(?i)\bExplain this post with Grok\b"),
    re.compile(r"(?i)\bPost options\b"),
    re.compile(r"(?i)\bView quotes\b"),
    re.compile(r"(?i)\bShow more\b"),
    re.compile(r"(?i)\bImpressions(?:\s+\d+(?:,\d{3})*(?:\.\d+)?[KMB]?)?\b"),
    re.compile(r"(?i)\b\d+(?:,\d{3})*(?:\.\d+)?[KMB]?\s+Views\b"),
    re.compile(r"(?i)\bVideo\b"),
    re.compile(r"(?i)\bUnmute\b"),
    re.compile(r"(?i)\bVerified\b"),
)

_MIND_MIRROR_MOD = None
_MIND_MIRROR_TRIED = False


def _mind_mirror_mod():
    global _MIND_MIRROR_MOD, _MIND_MIRROR_TRIED
    if _MIND_MIRROR_TRIED:
        return _MIND_MIRROR_MOD
    _MIND_MIRROR_TRIED = True
    try:
        import mind_mirror as _mm
        _MIND_MIRROR_MOD = _mm
        return _mm
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at observational_memory.py:170: %s", type(_exc).__name__, _exc)
    try:
        import importlib.util

        sibling = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mind_mirror.py")
        if os.path.isfile(sibling):
            spec = importlib.util.spec_from_file_location("_om_mind_mirror", sibling)
            if spec is not None and spec.loader is not None:
                mod = importlib.util.module_from_spec(spec)
                sys.modules.setdefault("_om_mind_mirror", mod)
                spec.loader.exec_module(mod)
                _MIND_MIRROR_MOD = mod
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at observational_memory.py:183: %s", type(_exc).__name__, _exc)
    return _MIND_MIRROR_MOD


def _mind_mirror_strip_fn():
    mod = _mind_mirror_mod()
    fn = getattr(mod, "strip_social_ui_chrome", None) if mod is not None else None
    return fn if callable(fn) else None


def strip_ui_boilerplate(text: str) -> str:
    """Strip X/TikTok/GitHub/Chrome UI boilerplate, preserving newlines during line-strip."""
    out = str(text or "")
    fn = _mind_mirror_strip_fn()
    if fn is not None:
        with contextlib.suppress(Exception):
            out = str(fn(out) or "")
    for rx in _UI_CHROME_RXS:
        out = rx.sub(" ", out)
    out = re.sub(r"\s+", " ", out).strip()
    out = re.sub(r"\s+[·•|]\s+", " ", out).strip()
    return out.strip(" ·|-•")


def _is_pure_ad_or_stub(raw_text: str, cleaned: str) -> bool:
    mod = _mind_mirror_mod()
    fn = getattr(mod, "is_pure_ad", None) if mod is not None else None
    if callable(fn):
        with contextlib.suppress(Exception):
            if fn(raw_text, cleaned):
                return True
    if not cleaned:
        return bool(str(raw_text or "").strip())
    if re.match(r"(?i)^(?:order\s+now|order\s+online\s+in\s+minutes|promoted|sponsored)\b", cleaned):
        return True
    if re.fullmatch(r"(?:https?://)?[a-z0-9.-]+\.[a-z]{2,}/?", cleaned, re.IGNORECASE):
        return True
    return bool(
        re.search(
            r"(?i)(?:@starlink|order\s+online\s+in\s+minutes|get\s+fast,?\s+reliable\s+home\s+internet)",
            raw_text,
        )
        and _meaningful_len(cleaned) < 24
    )


def _sanitize_and_gate(raw_text: str) -> str:
    """Scrub secrets, strip chrome/ads on newline-preserving text, then normalize and gate."""
    scrubbed = scrub_secrets(str(raw_text or ""))
    raw_norm = re.sub(r"\s+", " ", scrubbed).strip()
    if not raw_norm:
        return ""
    cleaned = strip_ui_boilerplate(scrubbed)
    if not cleaned or _is_pure_ad_or_stub(scrubbed, cleaned):
        return ""
    words = re.findall(r"[A-Za-z0-9]+", cleaned)
    if cleaned != raw_norm and (_meaningful_len(cleaned) < 24 or len(words) <= 2):
        return ""
    return cleaned


def _add_months(d: date, months: int) -> date:
    total = (d.year * 12 + (d.month - 1)) + months
    year, month0 = divmod(total, 12)
    month = month0 + 1
    nxt = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    last_day = (nxt - timedelta(days=1)).day
    return date(year, month, min(d.day, last_day))


def resolve_three_dates(text: str, now_ts: float | None = None) -> dict:
    """Resolve observed / referenced dates from relative phrases in text."""
    now = time.time() if now_ts is None else float(now_ts)
    lt = time.localtime(now)
    observed = date(lt.tm_year, lt.tm_mon, lt.tm_mday)
    observed_hm = time.strftime("%H:%M", lt)
    raw = str(text or "")
    low = raw.lower()
    referenced = observed
    phrase: str | None = None
    kind = ""
    m = _ISO_RX.search(raw)
    if m:
        try:
            candidate = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            candidate = None
        if candidate is not None:
            referenced = candidate
            kind = "explicit"
            phrase = m.group(0)
    if kind != "explicit":
        m = _IN_N_RX.search(raw)
        if m:
            n = int(m.group(1))
            unit = m.group(2).lower()
            if unit.startswith("week"):
                referenced = observed + timedelta(days=7 * n)
            elif unit.startswith("month"):
                referenced = _add_months(observed, n)
            else:
                referenced = observed + timedelta(days=n)
            kind, phrase = "in_n", m.group(0)
        elif re.search(r"\btomorrow\b", low):
            referenced = observed + timedelta(days=1)
            kind, phrase = "tomorrow", "tomorrow"
        elif re.search(r"\byesterday\b", low):
            referenced = observed - timedelta(days=1)
            kind, phrase = "yesterday", "yesterday"
        elif re.search(r"\bnext week\b", low):
            referenced = observed + timedelta(days=7)
            kind, phrase = "next_week", "next week"
        elif re.search(r"\btoday\b", low):
            kind, phrase = "today", "today"
        else:
            m_dmy = _DAY_MONTH_YY_RX.search(raw)
            if m_dmy:
                day = int(m_dmy.group(1))
                month = _MONTHS.get(m_dmy.group(2).lower().strip("."))
                yr_raw = int(m_dmy.group(3))
                year = 2000 + yr_raw if yr_raw < 100 else yr_raw
                if month:
                    try:
                        candidate = date(year, month, day)
                    except ValueError:
                        candidate = None
                    if candidate is not None:
                        referenced = candidate
                        kind, phrase = "day_month_year", m_dmy.group(0)
            if kind != "day_month_year":
                m = _MONTH_DAY_RX.search(raw)
                if m:
                    month = _MONTHS.get(m.group(1).lower().strip("."))
                    if month:
                        day = int(m.group(2))
                        year = int(m.group(3)) if m.group(3) else observed.year
                        try:
                            candidate = date(year, month, day)
                        except ValueError:
                            candidate = None
                        if candidate is not None:
                            if not m.group(3) and (month, day) < (observed.month, observed.day):
                                try:
                                    candidate = date(year + 1, month, day)
                                except ValueError:
                                    candidate = None
                            if candidate is not None:
                                referenced = candidate
                                kind, phrase = "month_day", m.group(0)
    delta = (referenced - observed).days
    label = "today" if delta == 0 else f"{delta:+d}d"
    expansion = ""
    if phrase and kind in ("tomorrow", "yesterday", "in_n", "next_week", "month_day") and referenced != observed:
        expansion = f"(meaning {referenced.isoformat()})"
    return {
        "observed_date": observed.isoformat(),
        "observed_hm": observed_hm,
        "referenced_date": referenced.isoformat(),
        "relative_label": label,
        "inline_expansion": expansion,
        "matched_phrase": phrase or "",
    }


def _assigned_value(text: str) -> tuple[str, str] | None:
    """Return (subject_slug, value_slug) for 'subject is/=/: value' assignments."""
    m = _ASSIGN_RX.search(str(text or ""))
    if not m:
        return None
    subject = re.sub(r"[^a-z0-9]+", " ", m.group(1).lower()).strip()
    subject = " ".join(w for w in subject.split() if w not in _STOP)
    if not subject or len(subject) < 3:
        return None
    value = m.group(2).strip().strip("\"'.,;()[]").lower()
    if not value:
        return None
    # Keep the subject to its last 4 words (handles 'the primary model is x').
    subject = " ".join(subject.split()[-4:])
    return subject, value


def classify_observation(text: str) -> tuple[str, str, str]:
    """Return (emoji, category, subject_key) for one observation text."""
    raw = str(text or "")
    low = raw.lower()
    assign = _assigned_value(raw)
    # GitHub sign-in chrome is not a red constraint: drop those phrases first.
    low_classify = re.sub(r"\bmust\s+(?:be\s+signed\s+in|log\s+in)\b", " ", low)
    if _RED_RX.search(low_classify):
        emoji = "🔴"
        if re.search(r"\b(deadline|due)\b", low_classify):
            category = "deadline"
        elif re.search(r"\b(decided|decision)\b", low_classify):
            category = "decision"
        elif re.search(r"\b(must|never|hard rule|do not|constraint)\b", low_classify):
            category = "constraint"
        elif re.search(r"\b(money|gel|invoice|paid|deal)\b", low):
            category = "money"
        elif re.search(r"\b(blocker|blocked|bug|crash|broken|outage)\b", low):
            category = "blocker"
        elif re.search(r"\bgoal\b", low):
            category = "goal"
        elif re.search(r"\bidentity\b", low):
            category = "identity"
        elif assign:
            category = "decision"
        else:
            category = "priority"
    elif _YELLOW_RX.search(raw):
        emoji = "🟡"
        if re.search(r"\b(prefer|likes)\b", low):
            category = "preference"
        elif re.search(r"\b(hypothesis|maybe|probably)\b", low):
            category = "hypothesis"
        elif re.search(r"\b(repo|github)\b", low):
            category = "repo"
        elif re.search(r"\b(code|coding|build|refactor|python|library|framework)\b", low):
            category = "coding"
        else:
            category = "tool"
    else:
        emoji = "🟢"
        category = "status" if re.search(r"\b(status|done|ok|complete|running)\b", low) else "info"
    if assign:
        subject_key = assign[0].replace(" ", "_")
    else:
        words = [w for w in re.findall(r"[a-z0-9]+", low) if w not in _STOP and len(w) > 2]
        subject_key = "_".join(words[:3]) or category
    return emoji, category, subject_key


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", scrub_secrets(str(text or ""))).strip()


def _meaningful_len(text: str) -> int:
    return sum(1 for ch in str(text or "") if ch.isalnum())


def _item_text(item) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        for key in ("text", "content", "message", "prompt", "title", "summary", "goal", "note"):
            value = item.get(key)
            if value:
                return str(value)
        return json.dumps(item, ensure_ascii=False, default=str)
    return str(item or "")


def _ensure_files(root: str | None = None) -> dict[str, str]:
    p = _paths(root)
    os.makedirs(p["dir"], exist_ok=True)
    if not os.path.exists(p["observations"]) or os.path.getsize(p["observations"]) == 0:
        with open(p["observations"], "w", encoding="utf-8") as f:
            f.write(OBS_HEADER)
    for key in ("raw_buffer", "ledger"):
        if not os.path.exists(p[key]):
            with open(p[key], "a", encoding="utf-8"):
                pass
    return p


def _read_meta(p: dict[str, str]) -> dict:
    try:
        with open(p["meta"], encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_meta(p: dict[str, str], meta: dict) -> None:
    _atomic_write_text(p["meta"], json.dumps(meta, indent=2, ensure_ascii=False, sort_keys=True))


def _atomic_write_text(path: str, text: str) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _count_lines(path: str) -> int:
    if not os.path.exists(path):
        return 0
    try:
        with open(path, encoding="utf-8") as f:
            return sum(1 for line in f if line.strip())
    except OSError:
        return 0


def _update_meta(root: str | None = None, **updates) -> dict:
    p = _paths(root)
    meta = _read_meta(p)
    meta.update(updates)
    meta["counts"] = {
        "observations": _count_lines(p["observations"]),
        "raw_buffer": _count_lines(p["raw_buffer"]),
        "superseded": _count_lines(p["ledger"]),
    }
    meta["root"] = _root(root)
    _write_meta(p, meta)
    return meta


def _parse_obs_line(line: str, current_date: str = "") -> dict | None:
    m = re.match(
        r"^- (?P<emoji>\S+)\s+(?P<hm>\d{2}:\d{2})\s+"
        r"\[obs=(?P<obs>[^\]|]+)\|ref=(?P<ref>[^\]|]+)\|rel=(?P<rel>[^\]]+)\]\s+"
        r"\((?P<cat>[^)]*)\)\s+(?P<text>.*)$",
        line.strip(),
    )
    if not m:
        return None
    return {
        "emoji": m.group("emoji"),
        "hm": m.group("hm"),
        "observed_date": m.group("obs").strip() or current_date,
        "referenced_date": m.group("ref").strip(),
        "relative_label": m.group("rel").strip(),
        "category": m.group("cat").strip(),
        "text": m.group("text").strip(),
        "line": line.rstrip("\n"),
    }


def _all_observation_rows(p: dict[str, str]) -> list[dict]:
    rows: list[dict] = []
    if not os.path.exists(p["observations"]):
        return rows
    current_date = ""
    with open(p["observations"], encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if stripped.startswith("## Date:"):
                current_date = stripped.split(":", 1)[-1].strip()
                continue
            parsed = _parse_obs_line(line, current_date)
            if parsed:
                rows.append(parsed)
    return rows


def _events_path(root: str | None = None) -> str:
    return os.path.join(_root(root), "mind", "events.jsonl")


def _norm_key(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def _is_near_dup_text(candidate: str, existing_texts: list[str]) -> bool:
    cand_key = _norm_key(candidate)
    if not cand_key:
        return True
    cand_assign = _assigned_value(candidate)
    cand_toks = _tokens(candidate)
    for ex in existing_texts:
        if _norm_key(ex) == cand_key:
            return True
        if len(cand_toks) >= 4:
            ex_assign = _assigned_value(ex)
            if cand_assign and ex_assign and cand_assign[0] == ex_assign[0] and cand_assign[1] != ex_assign[1]:
                continue
            ex_toks = _tokens(ex)
            if _jaccard(cand_toks, ex_toks) >= 0.78:
                return True
    return False


def _rebuild_fts(root: str | None = None) -> dict:
    p = _ensure_files(root)
    conn = sqlite3.connect(p["db"])
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS om_fts USING fts5("
            "text, source, emoji, category, observed_date, referenced_date, relative_label)"
        )
        conn.execute("DELETE FROM om_fts")
        rows: list[tuple] = []
        for row in _all_observation_rows(p):
            cleaned_obs = _sanitize_and_gate(row["text"])
            if not cleaned_obs:
                continue
            rows.append((
                cleaned_obs, "observations", row["emoji"], row["category"],
                row["observed_date"], row["referenced_date"], row["relative_label"],
            ))
        ev_path = _events_path(root)
        if os.path.exists(ev_path):
            with open(ev_path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    raw_ev = _item_text(ev) if isinstance(ev, dict) else str(ev)
                    text = _sanitize_and_gate(raw_ev)
                    if text:
                        emoji, category, _ = classify_observation(text)
                        rows.append((text, "mind/events", emoji, category, "", "", ""))
        if os.path.exists(p["raw_buffer"]):
            with open(p["raw_buffer"], encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    raw_buf = str(rec.get("text") or "") if isinstance(rec, dict) else ""
                    text = _sanitize_and_gate(raw_buf)
                    if text:
                        rows.append((
                            text, "raw_buffer", str(rec.get("emoji") or ""),
                            str(rec.get("category") or ""),
                            str(rec.get("observed_date") or ""),
                            str(rec.get("referenced_date") or ""),
                            str(rec.get("relative_label") or ""),
                        ))
        conn.executemany(
            "INSERT INTO om_fts (text, source, emoji, category, observed_date, referenced_date, relative_label)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
        return {"ok": True, "indexed": len(rows)}
    finally:
        conn.close()


def observe(items, *, root: str | None = None, threshold_chars: int = 30000, force: bool = True) -> dict:
    """Append items to raw buffer; flush new observation lines when forced/full."""
    p = _ensure_files(root)
    cleaned: list[str] = []
    for item in list(items or []):
        text = _sanitize_and_gate(_item_text(item))
        if text:
            cleaned.append(text)
    now = time.time()
    existing_rows = _all_observation_rows(p)
    existing_all_keys = {_norm_key(r["text"]) for r in existing_rows}
    existing_by_day: dict[str, list[str]] = {}
    for r in existing_rows:
        existing_by_day.setdefault(r["observed_date"], []).append(r["text"])

    records = []
    skipped = 0
    batch_keys: set[str] = set()
    batch_by_day: dict[str, list[str]] = {}
    for text in cleaned:
        emoji, category, subject_key = classify_observation(text)
        dates = resolve_three_dates(text, now)
        day = dates["observed_date"]
        key = _norm_key(text)
        if key in existing_all_keys or key in batch_keys:
            skipped += 1
            continue
        day_candidates = existing_by_day.get(day, []) + batch_by_day.get(day, [])
        if _is_near_dup_text(text, day_candidates):
            skipped += 1
            continue
        batch_keys.add(key)
        batch_by_day.setdefault(day, []).append(text)
        records.append({
            "ts": now, "text": text, "emoji": emoji, "category": category,
            "subject_key": subject_key, **dates,
        })
    if records:
        with open(p["raw_buffer"], "a", encoding="utf-8") as f:
            for rec in records:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    try:
        raw_chars = os.path.getsize(p["raw_buffer"])
    except OSError:
        raw_chars = 0
    flushed = bool(force or raw_chars >= int(threshold_chars))
    added = 0
    if flushed and records:
        with open(p["observations"], encoding="utf-8") as f:
            existing = f.read()
        if not existing.startswith(OBS_HEADER):
            existing = OBS_HEADER + existing.lstrip("\n") if existing.strip() else OBS_HEADER
        grouped: dict[str, list[str]] = {}
        order: list[str] = []
        for rec in records:
            line_text = rec["text"]
            expansion = rec.get("inline_expansion") or ""
            line = (
                f"- {rec['emoji']} {rec['observed_hm']} "
                f"[obs={rec['observed_date']}|ref={rec['referenced_date']}|rel={rec['relative_label']}] "
                f"({rec['category']}) {line_text}"
            )
            if expansion:
                line = f"{line} {expansion}"
            day = rec["observed_date"]
            if day not in grouped:
                grouped[day] = []
                order.append(day)
            grouped[day].append(line)
            added += 1
        if grouped:
            # Append strictly at END (prefix bytes unchanged => KV-cache hit).
            suffix_parts: list[str] = []
            headings = re.findall(r"^## Date: (.+)$", existing, flags=re.MULTILINE)
            last_heading = headings[-1].strip() if headings else ""
            for day in order:
                if day == last_heading and grouped[day]:
                    suffix_parts.append("\n".join(grouped[day]) + "\n")
                    last_heading = ""
                else:
                    suffix_parts.append(f"\n## Date: {day}\n" + "\n".join(grouped[day]) + "\n")
            with open(p["observations"], "a", encoding="utf-8") as f:
                if not existing.endswith("\n"):
                    f.write("\n")
                f.write("".join(suffix_parts))
        _rebuild_fts(root)
    meta = _update_meta(root, last_observed_ts=now, raw_chars=raw_chars)
    return {
        "ok": True, "root": _root(root), "appended_raw": len(records),
        "flushed": flushed, "added": added, "observations_added": added,
        "duplicates_skipped": skipped, "raw_chars": raw_chars, "meta": meta,
    }


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", str(text or "").lower()) if len(w) >= 3}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def reflect(*, root: str | None = None, threshold_chars: int = 40000, force: bool = False) -> dict:
    """Supersede contradicted/stale/noisy observations; write clean file atomically."""
    p = _ensure_files(root)
    with open(p["observations"], encoding="utf-8") as f:
        content = f.read()
    chars_before = len(content)
    if not force and chars_before < int(threshold_chars):
        return {
            "ok": True, "reflected": False, "reason": "below_threshold",
            "superseded": 0, "superseded_count": 0, "dropped_green": 0,
            "chars_before": chars_before, "chars_after": chars_before, "chars_saved": 0,
        }
    rows = _all_observation_rows(p)
    superseded_idx: dict[int, dict] = {}
    # 1. Re-clean historical rows through _sanitize_and_gate (drop chrome/ads).
    for idx, row in enumerate(rows):
        cleaned = _sanitize_and_gate(row["text"])
        if not cleaned:
            superseded_idx[idx] = {
                "superseded_line": row["line"],
                "superseded_by": "",
                "reason": "ui_chrome_or_ad_cleaned",
                "ts": time.time(),
            }
            continue
        if cleaned != row["text"]:
            row["text"] = cleaned
            row["line"] = (
                f"- {row['emoji']} {row['hm']} "
                f"[obs={row['observed_date']}|ref={row['referenced_date']}|rel={row['relative_label']}] "
                f"({row['category']}) {cleaned}"
            )

    # 2. Collapse near-duplicate rows on the same day (keeping longest/newest).
    by_day: dict[str, list[int]] = {}
    for idx, row in enumerate(rows):
        if idx in superseded_idx:
            continue
        by_day.setdefault(row["observed_date"], []).append(idx)
    for _day, day_idxs in by_day.items():
        for pos, idx in enumerate(day_idxs):
            if idx in superseded_idx:
                continue
            row = rows[idx]
            for later_idx in day_idxs[pos + 1:]:
                if later_idx in superseded_idx:
                    continue
                later = rows[later_idx]
                if _is_near_dup_text(row["text"], [later["text"]]):
                    # Keep the longer / newer observation.
                    drop_idx = later_idx if len(row["text"]) > len(later["text"]) else idx
                    keep_idx = idx if drop_idx == later_idx else later_idx
                    superseded_idx[drop_idx] = {
                        "superseded_line": rows[drop_idx]["line"],
                        "superseded_by": rows[keep_idx]["line"],
                        "reason": "near_duplicate_collapsed",
                        "ts": time.time(),
                    }
                    if drop_idx == idx:
                        break

    # 3. Group by subject key, file order = oldest..newest; supersede conflicts.
    by_subject: dict[str, list[int]] = {}
    for idx, row in enumerate(rows):
        if idx in superseded_idx:
            continue
        _, _, subject_key = classify_observation(row["text"])
        row["_subject"] = subject_key
        row["_assign"] = _assigned_value(row["text"])
        by_subject.setdefault(subject_key, []).append(idx)
    for subject_key, idxs in by_subject.items():
        if len(idxs) < 2:
            continue
        winner_idx = idxs[-1]
        winner = rows[winner_idx]
        winner_value = winner["_assign"][1] if winner["_assign"] else None
        for idx in idxs[:-1]:
            row = rows[idx]
            value = row["_assign"][1] if row["_assign"] else None
            explicit_conflict = bool(
                row["_assign"] and winner["_assign"] and value != winner_value
            )
            jaccard_conflict = False
            if not explicit_conflict and winner_value is not None and value is not None and value != winner_value:
                jaccard_conflict = _jaccard(_tokens(row["text"]), _tokens(winner["text"])) >= 0.68
            if explicit_conflict or jaccard_conflict:
                superseded_idx[idx] = {
                    "superseded_line": row["line"],
                    "superseded_by": winner["line"],
                    "reason": f"superseded_assignment:{subject_key}",
                    "ts": time.time(),
                }
    # 4. Drop stale greens only when over threshold.
    dropped_green = 0
    if chars_before >= int(threshold_chars):
        remaining_chars = chars_before
        for idx, row in enumerate(rows):
            if remaining_chars < int(threshold_chars):
                break
            if idx in superseded_idx or row["emoji"] != "🟢":
                continue
            superseded_idx[idx] = {
                "superseded_line": row["line"],
                "superseded_by": "",
                "reason": "stale_green_over_threshold",
                "ts": time.time(),
            }
            remaining_chars -= len(row["line"]) + 1
            dropped_green += 1
    if superseded_idx:
        with open(p["ledger"], "a", encoding="utf-8") as f:
            for idx in sorted(superseded_idx):
                f.write(json.dumps(superseded_idx[idx], ensure_ascii=False) + "\n")
    kept = [row for idx, row in enumerate(rows) if idx not in superseded_idx]
    grouped: dict[str, list[str]] = {}
    order: list[str] = []
    for row in kept:
        day = row["observed_date"] or "unknown"
        if day not in grouped:
            grouped[day] = []
            order.append(day)
        grouped[day].append(row["line"])
    # Normalise: header, blank line, sections.
    lines_out = [OBS_HEADER.rstrip("\n")]
    for day in order:
        lines_out.append("")
        lines_out.append(f"## Date: {day}")
        lines_out.extend(grouped[day])
    new_content = "\n".join(lines_out) + "\n"
    _atomic_write_text(p["observations"], new_content)
    _rebuild_fts(root)
    meta = _update_meta(root, last_reflected_ts=time.time())
    chars_after = len(new_content)
    return {
        "ok": True, "reflected": True, "root": _root(root),
        "superseded": len(superseded_idx), "superseded_count": len(superseded_idx),
        "dropped_green": dropped_green,
        "superseded_reasons": [superseded_idx[i]["reason"] for i in sorted(superseded_idx)],
        "observations_remaining": len(kept),
        "chars_before": chars_before, "chars_after": chars_after,
        "chars_saved": max(0, chars_before - chars_after),
        "meta": meta,
    }


def _merge_scroll_events(cleaned_events: list[tuple[float, str]]) -> list[str]:
    """Merge near-duplicate scroll frames within 60s (Jaccard >= 0.60), keeping longest."""
    merged: list[dict] = []
    for ts, text in sorted(cleaned_events, key=lambda pair: pair[0]):
        toks = set(re.findall(r"[a-z0-9_]{2,}", text.lower()))
        target = None
        if toks:
            for cand in reversed(merged):
                if abs(ts - cand["ts"]) > 60:
                    continue
                cand_toks = cand["toks"]
                union = toks | cand_toks
                if union and len(toks & cand_toks) / len(union) >= 0.60:
                    target = cand
                    break
        if target is None:
            merged.append({"ts": ts, "text": text, "toks": toks})
        elif len(text) > len(target["text"]):
            target["text"] = text
            target["toks"] = toks
    return [m["text"] for m in merged]


def sync_sources(*, root: str | None = None, max_events: int = 120) -> dict:
    """Ingest new mind/events.jsonl rows (idempotent via meta cursor)."""
    p = _ensure_files(root)
    meta = _read_meta(p)
    cursor = int(meta.get("last_sync_cursor") or 0)
    ev_path = _events_path(root)
    cleaned_events: list[tuple[float, str]] = []
    total_lines = 0
    if os.path.exists(ev_path):
        with open(ev_path, encoding="utf-8") as f:
            lines = [ln for ln in f if ln.strip()]
        total_lines = len(lines)
        new_lines = lines[cursor: cursor + int(max_events)]
        for line in new_lines:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            raw_text = _item_text(ev)
            text = _sanitize_and_gate(raw_text)
            if not text:
                continue
            try:
                ts = float(ev.get("ts") or ev.get("created_ts") or 0.0) if isinstance(ev, dict) else 0.0
            except (TypeError, ValueError):
                ts = 0.0
            cleaned_events.append((ts, text))
        consumed = len(new_lines)
    else:
        consumed = 0
    items = _merge_scroll_events(cleaned_events)
    result = observe(items, root=root, force=True) if items else {"ok": True, "added": 0}
    new_cursor = cursor + consumed
    _update_meta(root, last_sync_cursor=new_cursor, mind_events_total=total_lines)
    return {
        "ok": True, "root": _root(root), "ingested": len(items),
        "added": int(result.get("added") or 0), "cursor": new_cursor,
        "previous_cursor": cursor, "mind_events_total": total_lines,
    }


def _safe_match(query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_]+", str(query or ""))
    return " OR ".join(f'"{tok}"' for tok in tokens)


_SOURCE_PRIORITY = {"observations": 0, "raw_buffer": 1, "mind/events": 2}


def _escape_like(token: str) -> str:
    return token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def query_fs(query: str, *, root: str | None = None, limit: int = 8) -> dict:
    """FTS5 MATCH query (LIKE fallback) with cross-source deduplication & priority."""
    p = _ensure_files(root)
    if not os.path.exists(p["db"]):
        _rebuild_fts(root)
    lim = max(1, int(limit))
    fetch_limit = max(lim * 10, 100)
    hits: list[dict] = []
    conn = sqlite3.connect(p["db"])
    try:
        conn.row_factory = sqlite3.Row
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='om_fts'"
        ).fetchone()
        if has_table:
            match = _safe_match(query)
            used_like = False
            rows = []
            if match:
                try:
                    rows = conn.execute(
                        "SELECT text, source, emoji, category, observed_date, "
                        "referenced_date, relative_label, bm25(om_fts) AS score "
                        "FROM om_fts WHERE om_fts MATCH ? ORDER BY score LIMIT ?",
                        (match, fetch_limit),
                    ).fetchall()
                except sqlite3.OperationalError:
                    used_like = True
            if used_like or not match:
                tokens = re.findall(r"[A-Za-z0-9_]+", str(query or ""))
                if tokens:
                    where = " AND ".join("text LIKE ? ESCAPE '\\'" for _ in tokens)
                    params = [f"%{_escape_like(tok)}%" for tok in tokens]
                else:
                    where = "text LIKE ? ESCAPE '\\'"
                    params = [f"%{_escape_like(str(query or ''))}%"]
                rows = conn.execute(
                    "SELECT text, source, emoji, category, observed_date, "
                    "referenced_date, relative_label, 0.0 AS score "
                    f"FROM om_fts WHERE {where} LIMIT ?",
                    (*params, fetch_limit),
                ).fetchall()
            dedup: dict[str, tuple[int, dict]] = {}
            for r in rows:
                text = str(r["text"] or "")
                key = _norm_key(text)
                if not key:
                    continue
                src = str(r["source"] or "")
                prio = _SOURCE_PRIORITY.get(src, 99)
                score = float(r["score"] if r["score"] is not None else 0.0)
                hit = {
                    "source": src, "text": text, "emoji": r["emoji"],
                    "category": r["category"],
                    "three_dates": {
                        "observed_date": r["observed_date"],
                        "referenced_date": r["referenced_date"],
                        "relative_label": r["relative_label"],
                    },
                    "observed_date": r["observed_date"],
                    "referenced_date": r["referenced_date"],
                    "relative_label": r["relative_label"],
                    "score": score,
                }
                if key not in dedup:
                    dedup[key] = (prio, hit)
                else:
                    cur_prio, cur_hit = dedup[key]
                    best_score = min(float(cur_hit["score"]), score)
                    if prio < cur_prio:
                        hit["score"] = best_score
                        dedup[key] = (prio, hit)
                    else:
                        cur_hit["score"] = best_score
            ranked = sorted(
                dedup.values(),
                key=lambda item: (float(item[1]["score"]), item[0]),
            )
            hits = [item[1] for item in ranked[:lim]]
    finally:
        conn.close()
    return {"ok": True, "query": query, "hits": hits, "count": len(hits), "root": _root(root)}


def render_cache_stable_block(*, root: str | None = None, max_chars: int = 1200) -> str:
    p = _ensure_files(root)
    rows = _all_observation_rows(p)
    picked = [r for r in reversed(rows) if r["emoji"] in ("🔴", "🟡")]
    if not picked:
        return ""
    lines: list[str] = []
    budget = int(max_chars)
    used = len("<observational_memory>\n</observational_memory>")
    for row in picked:
        line = row["line"]
        if used + len(line) + 1 <= budget:
            lines.append(line)
            used += len(line) + 1
            continue
        # Deterministic excerpt when full line exceeds remaining budget.
        avail = budget - used - 1
        if avail >= 80:
            header = (
                f"- {row['emoji']} {row['hm']} "
                f"[obs={row['observed_date']}|ref={row['referenced_date']}|rel={row['relative_label']}] "
                f"({row['category']}) "
            )
            body_budget = min(220, avail - len(header) - 3)
            if body_budget >= 24:
                excerpt = header + row["text"][:body_budget].rstrip() + "..."
                lines.append(excerpt)
                used += len(excerpt) + 1
    if not lines:
        return ""
    lines.reverse()
    return "<observational_memory>\n" + "\n".join(lines) + "\n</observational_memory>"


def status(*, root: str | None = None) -> dict:
    p = _ensure_files(root)
    meta = _read_meta(p)
    rows = _all_observation_rows(p)
    return {
        "ok": True, "root": _root(root), "om_dir": p["dir"],
        "observations": len(rows), "observation_count": len(rows),
        "raw_buffer": _count_lines(p["raw_buffer"]),
        "superseded": _count_lines(p["ledger"]),
        "chars": os.path.getsize(p["observations"]) if os.path.exists(p["observations"]) else 0,
        "meta": meta,
        "last_observed_ts": meta.get("last_observed_ts"),
        "last_reflected_ts": meta.get("last_reflected_ts"),
        "last_sync_cursor": meta.get("last_sync_cursor", 0),
        "db_exists": os.path.exists(p["db"]),
    }


def _load_sibling_text() -> None:
    return None


def run_selftest() -> dict:
    base = os.environ.get("TMPDIR") or os.path.expanduser("~")
    td = tempfile.mkdtemp(prefix="om-selftest-", dir=base)
    try:
        checks: dict[str, bool] = {}
        # Fixed now: 2026-12-15 09:30 local.
        fixed = time.mktime(datetime(2026, 12, 15, 9, 30).timetuple())
        d_tomorrow = resolve_three_dates("ship it tomorrow", fixed)
        d_week = resolve_three_dates("in 1 week we launch", fixed)
        d_dec22 = resolve_three_dates("by Dec 22", fixed)
        checks["tomorrow"] = d_tomorrow["referenced_date"] == "2026-12-16" and d_tomorrow["relative_label"] == "+1d"
        checks["in_1_week"] = d_week["referenced_date"] == "2026-12-22" and d_week["inline_expansion"] == "(meaning 2026-12-22)"
        checks["by_dec_22"] = d_dec22["referenced_date"] == "2026-12-22"
        secret = "deploy key sk-" + "A1" * 12 + " now"
        r1 = observe([
            "primary model is muse-x",
            "primary model is deepseek-y",
            "deadline: pay invoice tomorrow",
            secret,
            "routine status check done",
        ], root=td, force=True)
        p = _paths(td)
        with open(p["observations"], encoding="utf-8") as f:
            before = f.read()
        r2 = observe(["primary model is deepseek-y", "new blocker: crash on startup"], root=td, force=True)
        with open(p["observations"], encoding="utf-8") as f:
            after = f.read()
        checks["prefix_stable"] = after.startswith(before)
        checks["header_wikilink"] = before.startswith(OBS_HEADER) and "[[OMEGA-APEX]]" in before
        checks["secret_scrubbed"] = "sk-" + "A1" * 12 not in after
        checks["observe_added"] = r1["added"] >= 4 and r2["added"] >= 1
        refl = reflect(root=td, force=True)
        checks["reflect_supersedes"] = refl["superseded_count"] >= 1
        with open(p["observations"], encoding="utf-8") as f:
            cleaned = f.read()
        checks["old_value_gone"] = "primary model is muse-x" not in cleaned and "deepseek-y" in cleaned
        checks["ledger_written"] = _count_lines(p["ledger"]) >= 1 and cleaned.startswith(OBS_HEADER)
        q = query_fs("deepseek-y", root=td)
        checks["fts_query"] = q["count"] >= 1 and any("deepseek" in h["text"] for h in q["hits"])
        block = render_cache_stable_block(root=td, max_chars=1200)
        checks["block"] = block.startswith("<observational_memory>") and "deepseek" in block
        ok = all(checks.values())
        return {"ok": ok, "checks": checks, "root": td,
                "reflect": refl, "query_count": q["count"]}
    finally:
        import shutil
        shutil.rmtree(td, ignore_errors=True)


def semantic_prune_items(focus, items, *, threshold=0.70):
    """Decision-2 relevance prune of memory items against ``focus``.

    Thin wrapper over ``omega_core.decisions.prune_context_batch``; any import
    or API failure degrades gracefully to all items unchanged (``pruned=False``)
    so memory recall never loses items to a dead judge.
    """
    all_items = list(items or [])
    thr = float(threshold)
    fallback = {
        "ok": True,
        "skipped": True,
        "items": all_items,
        "kept_items": all_items,
        "scores": [],
        "pruned": False,
        "model": "models/gemini-decision-2",
        "kept_count": len(all_items),
        "input_count": len(all_items),
        "threshold": thr,
    }
    try:
        from omega_core.decisions import prune_context_batch
    except Exception:
        return fallback
    try:
        res = prune_context_batch(str(focus or ""), all_items, threshold=thr)
    except Exception:
        return fallback
    if isinstance(res, dict) and isinstance(res.get("items"), list):
        return res
    return fallback


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="observational_memory — 3-date OM + FTS5 raw log")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_obs = sub.add_parser("observe")
    p_obs.add_argument("--text", action="append", default=[])
    p_obs.add_argument("text_pos", nargs="*")
    p_ref = sub.add_parser("reflect")
    p_ref.add_argument("--force", action="store_true")
    sub.add_parser("sync")
    p_q = sub.add_parser("query")
    p_q.add_argument("query_pos", nargs="*")
    p_q.add_argument("--q", default="")
    p_q.add_argument("--limit", type=int, default=8)
    sub.add_parser("block")
    sub.add_parser("status")
    sub.add_parser("selftest")
    args = ap.parse_args(argv)
    if args.cmd == "observe":
        texts = list(args.text or []) + list(args.text_pos or [])
        result = observe(texts, force=True)
    elif args.cmd == "reflect":
        result = reflect(force=bool(args.force))
    elif args.cmd == "sync":
        result = sync_sources()
    elif args.cmd == "query":
        result = query_fs(args.q or " ".join(args.query_pos or ""), limit=args.limit)
    elif args.cmd == "block":
        print(render_cache_stable_block())
        return 0
    elif args.cmd == "selftest":
        result = run_selftest()
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result.get("ok") else 1
    else:
        result = status()
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
