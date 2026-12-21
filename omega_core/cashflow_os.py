"""OMEGA APEX v14.0 — Autonomous Self-Evolving UK-10K Cashflow OS (`omega cashflow`).

Built for zero-babysitting, zero-capital-blowup execution (2,000 GEL -> 10,000+ GEL in 60 days):
1. Principal Ring-Fence: 2,000 GEL floor is NEVER risked on negative-EV gambling; every
   trading/Polymarket signal is hard-tagged `PAPER_ALERT_ONLY_PROTECT_2000_GEL`.
2. Zero-LLM 24/7 Multi-Lane Cash Radar (`scan_cashflow_lanes()`):
   - `superteam_usdc`: Live Superteam Earn API (Solana USDC, 100% Georgia-collectible).
   - `algora_github`: Anti-honeypot verified Algora/Opire/starred GitHub bounties.
   - `hn_freelance`: Live Hacker News monthly hiring/freelance threads (BUYERS ONLY).
   - `remote_contract`: Live Remotive/Himalayas remote contract/freelance dev gigs.
   - `polymarket_resolution`: Short-horizon (<14d) liquid resolution-logic alerts (alert-only).
3. Zero-LLM Self-Evolving UCB1 Bandit (`evolve_cashflow()`):
   - Tracks attempts, wins, real USD/GEL earned, and hours spent per lane in SQLite
     (`~/.antigem/omega/cashflow.db`). Automatically shifts ranking weights toward lanes
     producing real realized $/hr without burning a single LLM token.
4. Proof-First Pitch & Action Brief Generator (`pitch_opportunity()`):
   - Uses $0 Gemini REST when available, with instant deterministic offline fallback.
5. Live Obsidian Dashboard (`/sdcard/Documents/OmegaVault/UK_10K_MISSION.md`):
   - Live GEL/USD/GBP FX rate, 60-day countdown, required daily GEL pace, top queued wins.
"""
from __future__ import annotations

import datetime
import hashlib
import html
import json
import math
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from .errors import swallow as _omega_swallow

DEFAULT_START_GEL = 2000.0
DEFAULT_TARGET_GEL = 10000.0
DEFAULT_HORIZON_DAYS = 60
DEFAULT_USD_TO_GEL = 2.59
DEFAULT_GBP_TO_GEL = 3.36
OBSIDIAN_MISSION_PATH = "/sdcard/Documents/OmegaVault/UK_10K_MISSION.md"

LANE_DEFAULTS: dict[str, dict[str, Any]] = {
    "move37_grants": {"prior_ev": 1.75, "rail": "SOLANA_USDG_INSTAGRANT_GEORGIA"},
    "devpost_low_comp": {"prior_ev": 1.50, "rail": "DEVPOST_WIRE_WISE_BOG"},
    "superteam_usdc": {"prior_ev": 1.35, "rail": "SOLANA_USDC_DIRECT_GEORGIA"},
    "algora_github": {"prior_ev": 1.20, "rail": "ALGORA_CRYPTO_OR_STRIPE"},
    "hn_freelance": {"prior_ev": 1.05, "rail": "WISE_PAYONEER_BOG_SWIFT"},
    "remote_contract": {"prior_ev": 0.85, "rail": "PAYONEER_UPWORK_BOG"},
    "polymarket_resolution": {"prior_ev": 0.45, "rail": "PAPER_ALERT_ONLY_PROTECT_2000_GEL"},
}

_HTML_TAG_RX = re.compile(r"<[^>]+>")
_BUYER_SKILL_RX = re.compile(
    r"\b(?:python|typescript|next\.?js|react|node|rust|scrap\w*|automation|agent|ai|bot|api|fastapi|solana|full[- ]?stack|backend|contract|freelance|hourly|\$\d+)\b",
    re.IGNORECASE,
)
_SEEKING_WORK_RX = re.compile(r"^\s*(?:seeking\s+work|available\s+for|looking\s+for\s+work|for\s+hire)\b", re.IGNORECASE)
_US_ONLY_RX = re.compile(r"\b(?:us\s+only|usa\s+only|us\s+citizens?\s+only|must\s+be\s+based\s+in\s+(?:the\s+)?us|w-?2\s+only|on[- ]?site\s+only)\b", re.IGNORECASE)
_BUDGET_RX = re.compile(
    r"(?:\$|USD\s*)(\d{1,3}(?:,\d{3})+|\d{2,5})(?:\s*(?:-|to)\s*(?:\$|USD\s*)?(\d{1,3}(?:,\d{3})+|\d{2,5}))?(?:\s*/\s*(hr|hour|mo|month|week))?",
    re.IGNORECASE,
)
_NON_DEV_ROLE_RX = re.compile(r"\b(?:writer|copywriter|content\s+reviewer|bookkeep|sales\s+rep|recruiter|customer\s+support)\b", re.IGNORECASE)


def _strip_html(text: str, max_len: int = 800) -> str:
    clean = html.unescape(_HTML_TAG_RX.sub(" ", text or ""))
    return re.sub(r"\s+", " ", clean).strip()[:max_len]


def _http_get_json(url: str, timeout_s: int = 12) -> Any:
    hdrs = {
        "User-Agent": "OMEGA-CashflowOS/14.5 (+https://github.com/giorgibwork/Absolute-max)",
        "Accept": "application/json",
    }
    urlopen_patched = type(urllib.request.urlopen).__module__.startswith("unittest.mock")
    if not urlopen_patched:
        try:
            from curl_cffi import requests as _creq  # type: ignore

            r = _creq.get(url, impersonate="chrome131", timeout=timeout_s, headers=hdrs)
            if r.status_code == 200:
                return r.json()
        except Exception as _exc:
            _omega_swallow("cashflow_cffi", _exc, hot=True)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _fetch_live_fx() -> tuple[float, float, bool]:
    """Fetch live USD->GEL and GBP->GEL rates; fall back cleanly offline."""
    try:
        data = _http_get_json("https://open.er-api.com/v6/latest/USD", timeout_s=6)
        rates = data.get("rates") or {}
        usd_gel = float(rates.get("GEL") or 0.0)
        usd_gbp = float(rates.get("GBP") or 0.0)
        if usd_gel > 1.0 and usd_gbp > 0.2:
            return round(usd_gel, 4), round(usd_gel / usd_gbp, 4), True
    except Exception as _exc:
        _omega_swallow("cashflow_fx", _exc)
    return DEFAULT_USD_TO_GEL, DEFAULT_GBP_TO_GEL, False


def _db_path(paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(os.path.dirname(p.evolution_db), "cashflow.db")


def _connect(paths: OmegaPaths | None = None) -> sqlite3.Connection:
    dbp = _db_path(paths)
    con = sqlite3.connect(dbp, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS mission_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            start_gel REAL NOT NULL,
            target_gel REAL NOT NULL,
            start_ts INTEGER NOT NULL,
            deadline_ts INTEGER NOT NULL,
            usd_to_gel REAL NOT NULL,
            gbp_to_gel REAL NOT NULL,
            principal_ringfenced INTEGER NOT NULL DEFAULT 1,
            updated_ts INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS opportunities (
            opp_id TEXT PRIMARY KEY,
            lane TEXT NOT NULL,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            payout_usd REAL NOT NULL DEFAULT 0.0,
            est_hours REAL NOT NULL DEFAULT 8.0,
            georgia_rail TEXT NOT NULL,
            competition INTEGER NOT NULL DEFAULT 0,
            deadline_iso TEXT NOT NULL DEFAULT '',
            ev_score REAL NOT NULL DEFAULT 0.0,
            status TEXT NOT NULL DEFAULT 'discovered',
            summary TEXT NOT NULL DEFAULT '',
            raw_json TEXT NOT NULL DEFAULT '{}',
            first_seen_ts INTEGER NOT NULL,
            last_seen_ts INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts INTEGER NOT NULL,
            opp_id TEXT NOT NULL DEFAULT '',
            lane TEXT NOT NULL,
            status TEXT NOT NULL,
            amount_usd REAL NOT NULL DEFAULT 0.0,
            amount_gel REAL NOT NULL DEFAULT 0.0,
            hours_spent REAL NOT NULL DEFAULT 0.0,
            payout_rail TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS bandit_stats (
            lane TEXT PRIMARY KEY,
            attempts INTEGER NOT NULL DEFAULT 0,
            wins INTEGER NOT NULL DEFAULT 0,
            total_usd REAL NOT NULL DEFAULT 0.0,
            total_hours REAL NOT NULL DEFAULT 0.0,
            weight REAL NOT NULL DEFAULT 1.0,
            updated_ts INTEGER NOT NULL
        );
        """
    )
    now = int(time.time())
    row = con.execute("SELECT id FROM mission_config WHERE id = 1").fetchone()
    if not row:
        con.execute(
            """
            INSERT INTO mission_config(id, start_gel, target_gel, start_ts, deadline_ts, usd_to_gel, gbp_to_gel, principal_ringfenced, updated_ts)
            VALUES (1, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                DEFAULT_START_GEL,
                DEFAULT_TARGET_GEL,
                now,
                now + DEFAULT_HORIZON_DAYS * 86400,
                DEFAULT_USD_TO_GEL,
                DEFAULT_GBP_TO_GEL,
                now,
            ),
        )
    for lane, meta in LANE_DEFAULTS.items():
        con.execute(
            """
            INSERT OR IGNORE INTO bandit_stats(lane, attempts, wins, total_usd, total_hours, weight, updated_ts)
            VALUES (?, 0, 0, 0.0, 0.0, ?, ?)
            """,
            (lane, float(meta["prior_ev"]), now),
        )
    con.commit()
    return con


def _make_opp_id(lane: str, key: str) -> str:
    h = hashlib.sha256(f"{lane}:{key}".encode()).hexdigest()[:10]
    prefix = lane.split("_")[0][:4]
    return f"{prefix}_{h}"


def _bandit_weights(con: sqlite3.Connection) -> dict[str, float]:
    rows = con.execute("SELECT lane, weight FROM bandit_stats").fetchall()
    out = {k: float(v["prior_ev"]) for k, v in LANE_DEFAULTS.items()}
    for r in rows:
        out[str(r["lane"])] = float(r["weight"] or 1.0)
    return out


def _compute_ev_score(
    *,
    payout_usd: float,
    est_hours: float,
    competition: int,
    georgia_rail: str,
    lane_weight: float,
    deadline_iso: str = "",
) -> float:
    """Zero-LLM expected-value score prioritizing $/hr, Georgia collectibility & low crowd noise."""
    if georgia_rail.startswith("PAPER_ALERT_ONLY"):
        return round(min(25.0, max(5.0, payout_usd * 0.25) * lane_weight), 2)
    usd_per_hr = max(10.0, float(payout_usd)) / max(1.5, float(est_hours))
    crowd_pen = 1.0 / (1.0 + 0.12 * max(0, int(competition)))
    rail_mult = 1.25 if ("USDC" in georgia_rail or "BOG" in georgia_rail or "PAYONEER" in georgia_rail) else 0.95
    urgency = 1.0
    if deadline_iso:
        try:
            dt = datetime.datetime.fromisoformat(deadline_iso.replace("Z", "+00:00"))
            days_left = (dt - datetime.datetime.now(datetime.UTC)).total_seconds() / 86400.0
            if days_left < 0:
                return 0.0
            if 3.0 <= days_left <= 35.0:
                urgency = 1.20
            elif days_left < 2.0:
                urgency = 0.65
        except Exception as _exc:
            _omega_swallow("cashflow_deadline_parse", _exc)
    return round(usd_per_hr * crowd_pen * rail_mult * lane_weight * urgency, 2)


def _fetch_move37_grants(limit: int = 12) -> list[dict[str, Any]]:
    """Move-37 Contract Dissolution: live non-dilutive Solana Foundation Georgia/UK/Global Instagrants."""
    out: list[dict[str, Any]] = []
    try:
        items = _http_get_json("https://earn.superteam.fun/api/grants/?take=60", timeout_s=12)
        if not isinstance(items, list):
            return out
        for it in items:
            if not isinstance(it, dict):
                continue
            slug = str(it.get("slug") or "").strip()
            title = str(it.get("title") or "").strip()
            sp = (it.get("sponsor") or {}).get("name", "") if isinstance(it.get("sponsor"), dict) else ""
            mx = float(it.get("maxReward") or 0.0)
            tok = str(it.get("token") or "USDG").upper()
            blob = f"{title} {sp} {slug}".lower()
            # Prioritize Georgia-exclusive, UK, Global, and Agentic non-dilutive grants!
            if not slug or mx < 200.0:
                continue
            is_georgia = "georgia" in blob
            is_global_or_uk = any(k in blob for k in ("uk", "agentic", "global")) and "credit" not in blob and "webacy" not in blob
            if not (is_georgia or is_global_or_uk):
                continue
            comp = 2 if is_georgia else 6
            out.append({
                "opp_id": _make_opp_id("move37_grants", slug),
                "lane": "move37_grants",
                "title": f"[GRANT up to ${int(mx):,} {tok}] {title} ({sp})"[:140],
                "url": f"https://earn.superteam.fun/grants/{slug}",
                "payout_usd": min(mx, 5000.0) if mx >= 5000.0 else mx,
                "est_hours": 18.0 if mx >= 2000 else 6.0,
                "georgia_rail": "SOLANA_USDG_INSTAGRANT_GEORGIA",
                "competition": comp,
                "deadline_iso": "",
                "summary": f"Non-dilutive grant by {sp} (max ${int(mx):,} {tok}, no job interview, 72h review target). Georgia-eligible={is_georgia}.",
                "raw": {"slug": slug, "sponsor": sp, "max_reward": mx, "token": tok, "georgia_exclusive": is_georgia},
            })
            if len(out) >= limit:
                break
    except Exception as _exc:
        _omega_swallow("cashflow_move37_grants", _exc)
    return out


def _fetch_devpost_low_comp(limit: int = 8) -> list[dict[str, Any]]:
    """Move-37 Asymmetric Track Farming: live online Devpost hackathons ranked by Prize/Registrants ratio."""
    out: list[dict[str, Any]] = []
    try:
        d = _http_get_json(
            "https://devpost.com/api/hackathons?status[]=open&challenge_type[]=online&order_by=submission-deadline&per_page=25",
            timeout_s=12,
        )
        for h in (d.get("hackathons") or []):
            if not isinstance(h, dict):
                continue
            regs = int(h.get("registrations_count") or 0)
            nums = [int(x.replace(",", "")) for x in re.findall(r"\d[\d,]*", str(h.get("prize_amount") or "0"))]
            prize = max(nums) if nums else 0
            title = str(h.get("title") or "").strip()
            url = str(h.get("url") or "").strip()
            if prize < 5000 or regs > 2500 or not url:
                continue
            est_real_subs = max(12, int(regs * 0.10))
            ev_pool_share = round(min(4000.0, (prize / est_real_subs) * 2.5), 1)
            out.append({
                "opp_id": _make_opp_id("devpost_low_comp", str(h.get("id") or url)),
                "lane": "devpost_low_comp",
                "title": f"[HACK ${prize:,} / {regs} regs] {title}"[:140],
                "url": url,
                "payout_usd": ev_pool_share,
                "est_hours": 16.0,
                "georgia_rail": "DEVPOST_WIRE_WISE_BOG",
                "competition": max(2, est_real_subs // 10),
                "deadline_iso": "",
                "summary": f"Prize=${prize:,} | {regs} regs (~{est_real_subs} real subs) | Window: {h.get('submission_period_dates','')}. Target niche sponsor sub-tracks.",
                "raw": {"prize": prize, "regs": regs, "window": h.get("submission_period_dates", "")},
            })
            if len(out) >= limit:
                break
    except Exception as _exc:
        _omega_swallow("cashflow_devpost", _exc)
    return out


def _fetch_superteam_usdc(limit: int = 25) -> list[dict[str, Any]]:
    """Fetch live open Superteam Earn USDC bounties + projects (100% Georgia Solana-wallet collectible)."""
    out: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()
    urls = (
        f"https://earn.superteam.fun/api/listings/?take={max(10, limit)}&status=open",
        f"https://earn.superteam.fun/api/listings/?take={max(10, limit)}&status=open&type=project",
    )
    for api_url in urls:
        try:
            items = _http_get_json(api_url, timeout_s=12)
            if not isinstance(items, list):
                continue
            for it in items:
                if not isinstance(it, dict):
                    continue
                slug = str(it.get("slug") or "").strip()
                title = str(it.get("title") or "").strip()
                if not slug or not title or slug in seen_slugs:
                    continue
                seen_slugs.add(slug)
                token = str(it.get("token") or "USDC").upper()
                reward = float(it.get("rewardAmount") or 0.0)
                if reward < 100.0:
                    continue
                ltype = str(it.get("type") or "bounty").lower()
                due = str(it.get("deadline") or "")
                if "ukrainian student" in title.lower():
                    continue
                est_hrs = 12.0 if reward <= 600 else (28.0 if reward <= 3000 else 45.0)
                out.append({
                    "opp_id": _make_opp_id("superteam_usdc", slug),
                    "lane": "superteam_usdc",
                    "title": f"[${int(reward)} {token}] {title}"[:140],
                    "url": f"https://earn.superteam.fun/listing/{slug}",
                    "payout_usd": reward,
                    "est_hours": est_hrs,
                    "georgia_rail": "SOLANA_USDC_DIRECT_GEORGIA",
                    "competition": 6,
                    "deadline_iso": due,
                    "summary": f"Superteam Earn {ltype} paying {int(reward)} {token} on Solana (zero Stripe block in Georgia). Due {due[:10]}.",
                    "raw": {"slug": slug, "token": token, "type": ltype, "reward": reward, "deadline": due},
                })
        except Exception as _exc:
            _omega_swallow("cashflow_superteam", _exc)
    return out


def _fetch_hn_freelance_buyers(limit: int = 12) -> list[dict[str, Any]]:
    """Fetch LIVE buyer/hiring comments from the REAL monthly HN Freelancer & Who-is-Hiring threads."""
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    story_targets: list[tuple[str, str, int, bool]] = []

    # 1. Exact monthly Freelancer? Seeking freelancer? thread (filter by title so random posts never hijack slot 0)
    try:
        u1 = (
            "https://hn.algolia.com/api/v1/search_by_date?query="
            + urllib.parse.quote("Ask HN: Freelancer? Seeking freelancer?")
            + "&tags=story&hitsPerPage=5"
        )
        for st in (_http_get_json(u1, timeout_s=10).get("hits") or []):
            t = str(st.get("title") or "")
            sid = str(st.get("objectID") or "")
            if sid and "seeking freelancer" in t.lower() and int(st.get("num_comments") or 0) >= 3:
                story_targets.append((sid, t, 50, True))
                break
    except Exception as _exc:
        _omega_swallow("cashflow_hn_freelancer_story", _exc)

    # 2. Exact official `author_whoishiring` monthly "Who is hiring?" thread (avoids random "job market" rant stories!)
    try:
        u2 = "https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=6"
        for st in (_http_get_json(u2, timeout_s=10).get("hits") or []):
            t = str(st.get("title") or "")
            sid = str(st.get("objectID") or "")
            if sid and "who is hiring" in t.lower():
                story_targets.append((sid, t, 80, False))
                break
    except Exception as _exc:
        _omega_swallow("cashflow_hn_hiring_story", _exc)

    for sid, stitle, per_story, is_freelancer_thread in story_targets:
        try:
            cu = f"https://hn.algolia.com/api/v1/search_by_date?tags=comment,story_{sid}&hitsPerPage={per_story}"
            comments = _http_get_json(cu, timeout_s=10).get("hits") or []
            for c in comments:
                cid = str(c.get("objectID") or "")
                if not cid or cid in seen_ids:
                    continue
                txt = _strip_html(str(c.get("comment_text") or ""), max_len=900)
                if len(txt) < 55:
                    continue
                if _SEEKING_WORK_RX.search(txt) or _US_ONLY_RX.search(txt):
                    continue
                low = txt.lower()
                if is_freelancer_thread:
                    # On the Seeking Freelancer thread, skip freelancers advertising themselves ("SEEKING WORK")
                    if "seeking work" in low[:120] and "seeking freelancer" not in low[:160]:
                        continue
                    is_buyer = any(k in low for k in ("seeking freelancer", "hiring", "looking for", "need a", "budget", "contract", "project", "remote"))
                    if not is_buyer:
                        continue
                else:
                    if "remote" not in low:
                        continue
                    if not any(k in low for k in ("freelance", "contract", "part-time", "part time", "hourly", "project", "contractor", "worldwide", "global", "europe", "emea", "async")):
                        continue
                if not _BUYER_SKILL_RX.search(txt):
                    continue
                seen_ids.add(cid)
                bm = _BUDGET_RX.search(txt)
                est_usd = 1000.0
                if bm:
                    v1 = float(bm.group(1).replace(",", ""))
                    unit = (bm.group(3) or "").lower()
                    if unit in ("hr", "hour") and 20 <= v1 <= 250:
                        est_usd = round(v1 * 20.0, 1)
                    elif 200 <= v1 <= 15000:
                        est_usd = v1
                first_line = txt.split(" | ")[0][:110] if " | " in txt else txt[:110]
                out.append({
                    "opp_id": _make_opp_id("hn_freelance", cid),
                    "lane": "hn_freelance",
                    "title": f"[HN Remote Contract] {first_line}"[:140],
                    "url": f"https://news.ycombinator.com/item?id={cid}",
                    "payout_usd": est_usd,
                    "est_hours": 14.0,
                    "georgia_rail": "WISE_PAYONEER_BOG_SWIFT",
                    "competition": 4,
                    "deadline_iso": "",
                    "summary": txt[:320],
                    "raw": {"story_id": sid, "story_title": stitle, "author": c.get("author"), "created_at": c.get("created_at")},
                })
                if len(out) >= limit:
                    return out
        except Exception as _exc:
            _omega_swallow("cashflow_hn", _exc)
    return out


_GEO_BLOCK_TERMS = (
    "usa only", "us only", "united states only", "canada only", "latam only",
    "usa timezones", "(usa)", "us citizens only", "north america only",
)
_DEV_SKILL_TERMS = (
    "developer", "engineer", "python", "typescript", "full-stack", "fullstack",
    "backend", "frontend", "rust", "solana", "ai", "automation", "devops",
    "software", "node", "react", "ml", "data",
)


def _fetch_remote_contracts(limit: int = 16) -> list[dict[str, Any]]:
    """Fetch live global/EMEA remote software contracts in parallel across 4 sanctioned open JSON APIs."""
    from concurrent.futures import ThreadPoolExecutor

    def _ok_role(title: str, tags_blob: str, loc: str) -> bool:
        loc_low = (loc or "").strip().lower()
        lt = f"{loc_low} {title.lower()}"
        if any(blk in lt for blk in _GEO_BLOCK_TERMS):
            return False
        if loc_low in ("usa", "us", "united states", "canada"):
            return False
        if _NON_DEV_ROLE_RX.search(title):
            return False
        return any(k in f"{title} {tags_blob}".lower() for k in _DEV_SKILL_TERMS)

    def _from_remotive() -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        try:
            data = _http_get_json("https://remotive.com/api/remote-jobs?category=software-dev&limit=50", timeout_s=10)
            for j in (data.get("jobs") or []):
                if not isinstance(j, dict):
                    continue
                jtype = str(j.get("job_type") or "").lower()
                loc = str(j.get("candidate_required_location") or "")
                title = str(j.get("title") or "").strip()
                comp = str(j.get("company_name") or "").strip()
                url = str(j.get("url") or "").strip()
                tags = j.get("tags") or []
                if not title or not url or jtype not in ("contract", "freelance", "part_time"):
                    continue
                if not _ok_role(title, " ".join(str(t) for t in tags), loc):
                    continue
                rows.append({
                    "opp_id": _make_opp_id("remote_contract", str(j.get("id") or url)),
                    "lane": "remote_contract",
                    "title": f"[{jtype.upper()}] {title} @ {comp}"[:140],
                    "url": url,
                    "payout_usd": 1200.0,
                    "est_hours": 24.0,
                    "georgia_rail": "PAYONEER_UPWORK_BOG",
                    "competition": 10,
                    "deadline_iso": "",
                    "summary": f"Remotive | {comp} ({loc or 'Worldwide'}) | {jtype} | tags={','.join(str(t) for t in tags[:6])}",
                    "raw": {"source": "remotive", "id": j.get("id"), "company": comp, "location": loc},
                })
        except Exception as _exc:
            _omega_swallow("cashflow_remotive", _exc)
        return rows

    def _from_jobicy() -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        try:
            data = _http_get_json("https://jobicy.com/api/v2/remote-jobs?count=30&industry=dev", timeout_s=10)
            for j in (data.get("jobs") or []):
                if not isinstance(j, dict):
                    continue
                title = str(j.get("jobTitle") or "").strip()
                comp = str(j.get("companyName") or "").strip()
                url = str(j.get("url") or "").strip()
                loc = str(j.get("jobGeo") or "Anywhere")
                jtypes = [str(x).lower() for x in (j.get("jobTypeSlugs") or j.get("jobType") or [])]
                tags = " ".join(str(x) for x in (j.get("jobIndustry") or []))
                if not title or not url or not _ok_role(title, tags, loc):
                    continue
                is_contract = any(k in " ".join(jtypes) for k in ("contract", "freelance", "part-time"))
                label = "CONTRACT" if is_contract else "REMOTE-DEV"
                rows.append({
                    "opp_id": _make_opp_id("remote_contract", f"jobicy:{j.get('id') or url}"),
                    "lane": "remote_contract",
                    "title": f"[{label}] {title} @ {comp}"[:140],
                    "url": url,
                    "payout_usd": 1500.0 if is_contract else 1100.0,
                    "est_hours": 24.0,
                    "georgia_rail": "WISE_PAYONEER_BOG_SWIFT",
                    "competition": 9 if is_contract else 12,
                    "deadline_iso": "",
                    "summary": f"Jobicy | {comp} ({loc}) | {','.join(jtypes) or 'remote'}",
                    "raw": {"source": "jobicy", "id": j.get("id"), "company": comp, "location": loc},
                })
        except Exception as _exc:
            _omega_swallow("cashflow_jobicy", _exc)
        return rows

    def _from_himalayas() -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        try:
            data = _http_get_json("https://himalayas.app/jobs/api?limit=30", timeout_s=10)
            for j in (data.get("jobs") or []):
                if not isinstance(j, dict):
                    continue
                title = str(j.get("title") or "").strip()
                comp = str(j.get("companyName") or "").strip()
                url = str(j.get("applicationLink") or j.get("guid") or "").strip()
                locs = j.get("locationRestrictions") or []
                loc = ", ".join(str(x) for x in locs) if isinstance(locs, list) and locs else "Worldwide"
                emp = str(j.get("employmentType") or "Remote")
                tags = " ".join(str(x) for x in (j.get("categories") or []))
                if not title or not url or not _ok_role(title, tags, loc):
                    continue
                is_contract = any(k in emp.lower() for k in ("contract", "freelance", "part"))
                rows.append({
                    "opp_id": _make_opp_id("remote_contract", f"himalayas:{j.get('guid') or url}"),
                    "lane": "remote_contract",
                    "title": f"[{'CONTRACT' if is_contract else 'HIMALAYAS'}] {title} @ {comp}"[:140],
                    "url": url,
                    "payout_usd": 1400.0 if is_contract else 1000.0,
                    "est_hours": 24.0,
                    "georgia_rail": "WISE_PAYONEER_BOG_SWIFT",
                    "competition": 10 if is_contract else 13,
                    "deadline_iso": "",
                    "summary": f"Himalayas | {comp} ({loc}) | {emp}",
                    "raw": {"source": "himalayas", "company": comp, "location": loc, "employmentType": emp},
                })
        except Exception as _exc:
            _omega_swallow("cashflow_himalayas", _exc)
        return rows

    def _from_workingnomads() -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        try:
            data = _http_get_json("https://www.workingnomads.com/api/exposed_jobs/", timeout_s=10)
            if not isinstance(data, list):
                return rows
            for j in data[:40]:
                if not isinstance(j, dict):
                    continue
                title = str(j.get("title") or "").strip()
                comp = str(j.get("company_name") or "").strip()
                url = str(j.get("url") or "").strip()
                loc = str(j.get("location") or "Worldwide")
                cat = str(j.get("category_name") or "")
                tags = str(j.get("tags") or "")
                if not title or not url:
                    continue
                if "develop" not in cat.lower() and not _ok_role(title, tags, loc):
                    continue
                if not _ok_role(title, f"{cat} {tags}", loc):
                    continue
                rows.append({
                    "opp_id": _make_opp_id("remote_contract", f"wn:{url}"),
                    "lane": "remote_contract",
                    "title": f"[NOMADS] {title} @ {comp}"[:140],
                    "url": url,
                    "payout_usd": 1150.0,
                    "est_hours": 24.0,
                    "georgia_rail": "WISE_PAYONEER_BOG_SWIFT",
                    "competition": 11,
                    "deadline_iso": "",
                    "summary": f"WorkingNomads | {comp} ({loc}) | {cat} | {tags[:60]}",
                    "raw": {"source": "workingnomads", "company": comp, "location": loc},
                })
        except Exception as _exc:
            _omega_swallow("cashflow_workingnomads", _exc)
        return rows

    out: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(fn) for fn in (_from_remotive, _from_jobicy, _from_himalayas, _from_workingnomads)]
        for fut in futs:
            try:
                for row in fut.result(timeout=12):
                    u = row.get("url") or ""
                    if u and u not in seen_urls:
                        seen_urls.add(u)
                        out.append(row)
            except Exception as _exc:
                _omega_swallow("cashflow_remote_merge", _exc)
    # Prioritize true contract/freelance roles first
    out.sort(key=lambda r: (0 if "CONTRACT" in r["title"] or "FREELANCE" in r["title"] else 1, -float(r["payout_usd"])))
    return out[: max(1, int(limit))]


def _fetch_verified_bounties(limit: int = 12) -> list[dict[str, Any]]:
    """Pull anti-honeypot verified paid GitHub/Algora/Opire bounties from bounty_sniper v2."""
    out: list[dict[str, Any]] = []
    try:
        from .bounty_sniper import scan_bounties
        res = scan_bounties(limit=limit, min_usd=50, include_superteam=False)
        for b in (res.get("top_bounties") or []):
            ref = str(b.get("ref") or b.get("url") or "")
            if not ref:
                continue
            payout = float(b.get("payout_usd") or 0.0)
            comments = int(b.get("comments") or 0)
            stars = int(b.get("stars") or 0)
            rail = str(b.get("georgia_payout_rail") or "ALGORA_CRYPTO_OR_STRIPE")
            out.append({
                "opp_id": _make_opp_id("algora_github", ref),
                "lane": "algora_github",
                "title": f"[${int(payout)} ★{stars}] {ref}: {str(b.get('title') or '')[:80]}"[:140],
                "url": str(b.get("url") or ""),
                "payout_usd": payout,
                "est_hours": 10.0 if payout <= 500 else 20.0,
                "georgia_rail": rail,
                "competition": comments,
                "deadline_iso": "",
                "summary": f"Platform={b.get('platform')} | Stars={stars} | Comments={comments} | Solvability={b.get('solvability')}/100",
                "raw": b,
            })
    except Exception as _exc:
        _omega_swallow("cashflow_bounties", _exc)
    return out


def _fetch_polymarket_alerts(limit: int = 5) -> list[dict[str, Any]]:
    """Fetch short-horizon (<14d) Polymarket resolution-logic alerts — STRICTLY PAPER/ALERT ONLY."""
    out: list[dict[str, Any]] = []
    try:
        from .quant_lab import scan_polymarket_structural_edges
        res = scan_polymarket_structural_edges(limit=limit, min_liq=5000.0, verify_clob=False, max_days=14)
        for a in (res.get("short_horizon_alerts") or [])[:limit]:
            slug = str(a.get("slug") or "")
            if not slug:
                continue
            edge_pct = float(a.get("implied_yield_pct") or 0.0)
            out.append({
                "opp_id": _make_opp_id("polymarket_resolution", slug),
                "lane": "polymarket_resolution",
                "title": f"[ALERT ONLY <14d | {edge_pct:.1f}% gap] {str(a.get('question') or '')[:95]}"[:140],
                "url": f"https://polymarket.com/event/{a.get('event_slug') or slug}",
                "payout_usd": round(edge_pct * 5.0, 1),
                "est_hours": 2.0,
                "georgia_rail": "PAPER_ALERT_ONLY_PROTECT_2000_GEL",
                "competition": 2,
                "deadline_iso": str(a.get("end_date") or ""),
                "summary": f"YES={a.get('yes_price')} | Liq=${int(a.get('liq_usd') or 0)} | Ends {str(a.get('end_date') or '')[:10]}. VERIFY PRIMARY RESOLUTION SOURCE FIRST — NEVER RISK 2000 GEL FLOOR.",
                "raw": a,
            })
    except Exception as _exc:
        _omega_swallow("cashflow_poly", _exc)
    return out


def _write_obsidian_mission(status: dict[str, Any], vault_file: str = OBSIDIAN_MISSION_PATH, *, paths: OmegaPaths | None = None) -> bool:
    """Write live Obsidian UK-10K Mission Control dashboard (isolated away from /sdcard under OMEGA_HOME tests)."""
    try:
        if os.environ.get("OMEGA_HOME") and vault_file == OBSIDIAN_MISSION_PATH:
            base = os.path.dirname((paths or get_paths()).evolution_db)
            vault_file = os.path.join(base, "UK_10K_MISSION.md")
        p = Path(vault_file)
        p.parent.mkdir(parents=True, exist_ok=True)
        m = status["mission"]
        lines = [
            "# UK-10K Autonomous Cashflow Mission Control",
            "",
            f"- **Updated:** `{datetime.datetime.now(datetime.UTC).strftime('%Y-%m-%d %H:%M UTC')}`",
            f"- **Capital Progress:** `{m['current_gel']:,.1f} / {m['target_gel']:,.0f} GEL` (`{m['progress_pct']:.1f}%`) — Gap: **`{m['gap_gel']:,.1f} GEL`** (`${m['gap_usd']:,.1f} USD`)",
            "- **Principal Protection:** `2,000 GEL FLOOR RING-FENCED (ZERO GAMBLING)`",
            f"- **Countdown:** `{m['days_left']:.1f} days left` | Required Pace: **`+{m['required_gel_per_day']:,.1f} GEL/day`** (`+${m['required_usd_per_day']:,.1f}/day`)",
            f"- **Live FX:** `1 USD = {m['usd_to_gel']} GEL` | `1 GBP = {m['gbp_to_gel']} GEL`",
            "",
            "## Self-Evolving Lane Bandit Weights (Zero-LLM UCB1)",
            "| Lane | Weight | Attempts | Wins | Real USD Earned | Real $/hr |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for b in status.get("bandit", []):
            dph = round(b["total_usd"] / max(b["total_hours"], 0.1), 1) if b["total_hours"] > 0 else 0.0
            lines.append(f"| `{b['lane']}` | `{b['weight']:.2f}` | {b['attempts']} | {b['wins']} | ${b['total_usd']:,.0f} | ${dph:,.1f} |")
        lines += [
            "",
            "## Top Ranked Live Cash Opportunities (Georgia-Collectible First)",
            "| ID | Lane | Est USD | EV Score | Rail | Opportunity |",
            "|---|---|---:|---:|---|---|",
        ]
        for o in status.get("top_opportunities", [])[:15]:
            lines.append(f"| `{o['opp_id']}` | `{o['lane']}` | `${o['payout_usd']:,.0f}` | `{o['ev_score']:.1f}` | `{o['georgia_rail']}` | [{o['title'][:75]}]({o['url']}) |")
        lines += [
            "",
            "## Quick Commands",
            "- Refresh all 5 lanes (zero LLM): `omega cashflow scan`",
            "- Generate proof-first pitch / brief: `omega cashflow pitch <opp_id>`",
            "- Log pitch/PR/win (auto-evolves bandit): `omega cashflow log --opp <opp_id> --status won --usd 500 --hours 6`",
            "- Run self-evolution & prune expired: `omega cashflow evolve`",
            "",
        ]
        tmp = p.with_suffix(".md.tmp")
        tmp.write_text("\n".join(lines), encoding="utf-8")
        os.replace(tmp, p)
        return True
    except Exception as _exc:
        _omega_swallow("cashflow_obsidian", _exc)
        return False


def cashflow_status(*, limit: int = 12, write_obsidian: bool = True, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Return live 60-day UK-10K progress, bandit weights, and top queued opportunities."""
    t0 = time.perf_counter()
    con = _connect(paths)
    cfg = dict(con.execute("SELECT * FROM mission_config WHERE id = 1").fetchone())
    earned = con.execute(
        "SELECT COALESCE(SUM(amount_gel), 0.0) AS gel, COALESCE(SUM(amount_usd), 0.0) AS usd, COUNT(*) AS n FROM ledger WHERE status = 'won'"
    ).fetchone()
    earned_gel = float(earned["gel"] or 0.0)
    earned_usd = float(earned["usd"] or 0.0)
    current_gel = round(float(cfg["start_gel"]) + earned_gel, 1)
    target_gel = float(cfg["target_gel"])
    gap_gel = round(max(0.0, target_gel - current_gel), 1)
    usd_gel = float(cfg["usd_to_gel"] or DEFAULT_USD_TO_GEL)
    gbp_gel = float(cfg["gbp_to_gel"] or DEFAULT_GBP_TO_GEL)
    gap_usd = round(gap_gel / max(usd_gel, 0.1), 1)
    now = time.time()
    days_left = round(max(0.5, (float(cfg["deadline_ts"]) - now) / 86400.0), 1)
    req_gel_day = round(gap_gel / max(days_left, 0.5), 1)
    req_usd_day = round(gap_usd / max(days_left, 0.5), 1)
    prog_pct = round(min(100.0, (current_gel / max(target_gel, 1.0)) * 100.0), 1)

    top_rows = con.execute(
        """
        SELECT opp_id, lane, title, url, payout_usd, est_hours, georgia_rail, competition, deadline_iso, ev_score, status, summary
        FROM opportunities
        WHERE status IN ('discovered', 'pitched', 'pr_opened', 'in_review')
        ORDER BY ev_score DESC, payout_usd DESC
        LIMIT ?
        """,
        (max(1, int(limit)),),
    ).fetchall()
    bandit_rows = con.execute("SELECT lane, attempts, wins, total_usd, total_hours, weight FROM bandit_stats ORDER BY weight DESC").fetchall()
    counts = dict(con.execute("SELECT status, COUNT(*) FROM opportunities GROUP BY status").fetchall())
    con.close()

    res = {
        "ok": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "mission": {
            "start_gel": float(cfg["start_gel"]),
            "earned_gel": round(earned_gel, 1),
            "earned_usd": round(earned_usd, 1),
            "current_gel": current_gel,
            "target_gel": target_gel,
            "gap_gel": gap_gel,
            "gap_usd": gap_usd,
            "progress_pct": prog_pct,
            "days_left": days_left,
            "required_gel_per_day": req_gel_day,
            "required_usd_per_day": req_usd_day,
            "usd_to_gel": usd_gel,
            "gbp_to_gel": gbp_gel,
            "principal_ringfenced": bool(cfg["principal_ringfenced"]),
        },
        "pipeline_counts": counts,
        "bandit": [dict(r) for r in bandit_rows],
        "top_opportunities": [dict(r) for r in top_rows],
    }
    if write_obsidian:
        res["obsidian_updated"] = _write_obsidian_mission(res, paths=paths)
        res["obsidian_path"] = OBSIDIAN_MISSION_PATH
    return res


def scan_cashflow_lanes(
    *,
    lanes: list[str] | None = None,
    limit: int = 15,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Zero-LLM 24/7 multi-lane sweep across USDC bounties, Algora, HN buyers, contracts & <14d Poly alerts."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    ensure_dirs(p)
    con = _connect(p)
    now = int(time.time())

    usd_gel, gbp_gel, fx_live = _fetch_live_fx()
    if fx_live:
        con.execute("UPDATE mission_config SET usd_to_gel = ?, gbp_to_gel = ?, updated_ts = ? WHERE id = 1", (usd_gel, gbp_gel, now))

    weights = _bandit_weights(con)
    active_lanes = set(lanes) if lanes else set(LANE_DEFAULTS.keys())
    discovered: list[dict[str, Any]] = []
    lane_counts: dict[str, int] = {}

    fetchers = {
        "move37_grants": lambda: _fetch_move37_grants(12),
        "devpost_low_comp": lambda: _fetch_devpost_low_comp(8),
        "superteam_usdc": lambda: _fetch_superteam_usdc(25),
        "algora_github": lambda: _fetch_verified_bounties(12),
        "hn_freelance": lambda: _fetch_hn_freelance_buyers(12),
        "remote_contract": lambda: _fetch_remote_contracts(10),
        "polymarket_resolution": lambda: _fetch_polymarket_alerts(5),
    }

    from concurrent.futures import ThreadPoolExecutor, as_completed
    selected = [(lname, fn) for lname, fn in fetchers.items() if lname in active_lanes]
    with ThreadPoolExecutor(max_workers=min(5, max(1, len(selected)))) as ex:
        futs = {ex.submit(fn): lname for lname, fn in selected}
        for fut in as_completed(futs):
            lname = futs[fut]
            try:
                rows = fut.result(timeout=25) or []
            except Exception as _exc:
                _omega_swallow(f"cashflow_lane_{lname}", _exc)
                rows = []
            lane_counts[lname] = len(rows)
            discovered.extend(rows)

    upserted = 0
    for item in discovered:
        lane = item["lane"]
        ev = _compute_ev_score(
            payout_usd=float(item.get("payout_usd") or 0.0),
            est_hours=float(item.get("est_hours") or 8.0),
            competition=int(item.get("competition") or 0),
            georgia_rail=str(item.get("georgia_rail") or ""),
            lane_weight=float(weights.get(lane, 1.0)),
            deadline_iso=str(item.get("deadline_iso") or ""),
        )
        if ev <= 0.0:
            continue
        item["ev_score"] = ev
        con.execute(
            """
            INSERT INTO opportunities(
                opp_id, lane, title, url, payout_usd, est_hours, georgia_rail,
                competition, deadline_iso, ev_score, status, summary, raw_json, first_seen_ts, last_seen_ts
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'discovered', ?, ?, ?, ?)
            ON CONFLICT(opp_id) DO UPDATE SET
                title = excluded.title,
                payout_usd = excluded.payout_usd,
                competition = excluded.competition,
                deadline_iso = excluded.deadline_iso,
                ev_score = excluded.ev_score,
                summary = excluded.summary,
                raw_json = excluded.raw_json,
                last_seen_ts = excluded.last_seen_ts
            """,
            (
                item["opp_id"],
                lane,
                item["title"],
                item["url"],
                float(item["payout_usd"]),
                float(item["est_hours"]),
                item["georgia_rail"],
                int(item["competition"]),
                str(item.get("deadline_iso") or ""),
                ev,
                str(item.get("summary") or ""),
                json.dumps(item.get("raw") or {}, ensure_ascii=False)[:4000],
                now,
                now,
            ),
        )
        upserted += 1

    con.commit()
    con.close()

    st = cashflow_status(limit=limit, write_obsidian=True, paths=p)
    radar_path = os.path.join(os.path.dirname(p.evolution_db), "cashflow_radar.json")
    payload = {
        "ok": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "ts": now,
        "fx_live": fx_live,
        "lane_counts": lane_counts,
        "upserted": upserted,
        "mission": st["mission"],
        "bandit": st["bandit"],
        "top_opportunities": st["top_opportunities"],
        "radar_path": radar_path,
        "obsidian_path": OBSIDIAN_MISSION_PATH,
    }
    try:
        atomic_json_write(radar_path, payload)
    except Exception as _exc:
        _omega_swallow("cashflow_radar_save", _exc)
    return payload


def log_cashflow_outcome(
    *,
    opp_id: str,
    status: str,
    amount_usd: float = 0.0,
    hours_spent: float = 0.0,
    payout_rail: str = "",
    note: str = "",
    lane: str = "",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Log real pitch/PR/win/loss outcome and immediately update GEL ledger + UCB1 bandit."""
    valid_statuses = {"pitched", "pr_opened", "in_review", "won", "rejected", "ghosted", "skipped"}
    st = (status or "").strip().lower()
    if st not in valid_statuses:
        return {"ok": False, "error": f"invalid_status:{st} (use {sorted(valid_statuses)})"}

    con = _connect(paths)
    now = int(time.time())
    cfg = dict(con.execute("SELECT usd_to_gel FROM mission_config WHERE id = 1").fetchone())
    usd_gel = float(cfg["usd_to_gel"] or DEFAULT_USD_TO_GEL)

    row = con.execute("SELECT lane, georgia_rail FROM opportunities WHERE opp_id = ?", (opp_id,)).fetchone()
    resolved_lane = lane or (str(row["lane"]) if row else "hn_freelance")
    resolved_rail = payout_rail or (str(row["georgia_rail"]) if row else "WISE_PAYONEER_BOG_SWIFT")
    if row:
        con.execute("UPDATE opportunities SET status = ?, last_seen_ts = ? WHERE opp_id = ?", (st, now, opp_id))

    amt_usd = max(0.0, float(amount_usd or 0.0))
    amt_gel = round(amt_usd * usd_gel, 1) if st == "won" else 0.0
    hrs = max(0.0, float(hours_spent or 0.0))

    con.execute(
        """
        INSERT INTO ledger(ts, opp_id, lane, status, amount_usd, amount_gel, hours_spent, payout_rail, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (now, opp_id, resolved_lane, st, amt_usd, amt_gel, hrs, resolved_rail, note[:300]),
    )
    con.commit()
    con.close()

    ev = evolve_cashflow(paths=paths)
    return {
        "ok": True,
        "opp_id": opp_id,
        "lane": resolved_lane,
        "status": st,
        "amount_usd": amt_usd,
        "amount_gel": amt_gel,
        "bandit": ev["bandit"],
        "mission": ev["mission"],
    }


def evolve_cashflow(*, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Zero-LLM empirical self-evolution: prune expired leads, recompute UCB1 bandit weights, re-score queue."""
    t0 = time.perf_counter()
    con = _connect(paths)
    now = int(time.time())
    now_dt = datetime.datetime.now(datetime.UTC)

    expired = 0
    for r in con.execute("SELECT opp_id, deadline_iso FROM opportunities WHERE status = 'discovered' AND deadline_iso != ''").fetchall():
        try:
            dt = datetime.datetime.fromisoformat(str(r["deadline_iso"]).replace("Z", "+00:00"))
            if dt < now_dt:
                con.execute("UPDATE opportunities SET status = 'expired', ev_score = 0.0 WHERE opp_id = ?", (r["opp_id"],))
                expired += 1
        except Exception as _exc:
            _omega_swallow("cashflow_expire", _exc)

    total_attempts = 0
    lane_agg: dict[str, dict[str, float]] = {}
    for lane in LANE_DEFAULTS:
        r = con.execute(
            """
            SELECT
                SUM(CASE WHEN status IN ('pitched','pr_opened','won','rejected','ghosted') THEN 1 ELSE 0 END) AS att,
                SUM(CASE WHEN status = 'won' THEN 1 ELSE 0 END) AS wins,
                COALESCE(SUM(CASE WHEN status = 'won' THEN amount_usd ELSE 0.0 END), 0.0) AS usd,
                COALESCE(SUM(hours_spent), 0.0) AS hrs
            FROM ledger WHERE lane = ?
            """,
            (lane,),
        ).fetchone()
        att = int(r["att"] or 0)
        wins = int(r["wins"] or 0)
        usd = float(r["usd"] or 0.0)
        hrs = float(r["hrs"] or 0.0)
        total_attempts += att
        lane_agg[lane] = {"att": att, "wins": wins, "usd": usd, "hrs": hrs}

    new_weights: dict[str, float] = {}
    for lane, agg in lane_agg.items():
        prior = float(LANE_DEFAULTS[lane]["prior_ev"])
        att = int(agg["att"])
        wins = int(agg["wins"])
        usd = float(agg["usd"])
        hrs = float(agg["hrs"])
        if att == 0:
            weight = prior
        else:
            win_rate = wins / max(att, 1)
            realized_dph = (usd / max(hrs, 1.0)) if hrs > 0 else (usd / max(att * 4.0, 1.0))
            empirical = (0.65 * (realized_dph / 40.0)) + (0.85 * win_rate)
            explore = 0.35 * math.sqrt(math.log(max(total_attempts, 1) + 2.0) / (att + 1.0))
            alpha = min(0.85, att / (att + 3.0))
            weight = round(max(0.25, min(2.50, (1.0 - alpha) * prior + alpha * (empirical + explore))), 3)
        new_weights[lane] = weight
        con.execute(
            """
            UPDATE bandit_stats SET attempts = ?, wins = ?, total_usd = ?, total_hours = ?, weight = ?, updated_ts = ?
            WHERE lane = ?
            """,
            (att, wins, round(usd, 2), round(hrs, 2), weight, now, lane),
        )

    rescored = 0
    for r in con.execute(
        "SELECT opp_id, lane, payout_usd, est_hours, competition, georgia_rail, deadline_iso FROM opportunities WHERE status IN ('discovered', 'pitched', 'pr_opened', 'in_review')"
    ).fetchall():
        ev = _compute_ev_score(
            payout_usd=float(r["payout_usd"] or 0.0),
            est_hours=float(r["est_hours"] or 8.0),
            competition=int(r["competition"] or 0),
            georgia_rail=str(r["georgia_rail"] or ""),
            lane_weight=new_weights.get(str(r["lane"]), 1.0),
            deadline_iso=str(r["deadline_iso"] or ""),
        )
        con.execute("UPDATE opportunities SET ev_score = ? WHERE opp_id = ?", (ev, r["opp_id"]))
        rescored += 1

    con.commit()
    con.close()

    st = cashflow_status(limit=12, write_obsidian=True, paths=paths)
    return {
        "ok": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "expired_pruned": expired,
        "rescored": rescored,
        "bandit": st["bandit"],
        "mission": st["mission"],
        "obsidian_path": OBSIDIAN_MISSION_PATH,
    }


def pitch_opportunity(opp_id: str, *, use_llm: bool = True, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Generate a proof-first pitch / execution blueprint for a queued opportunity (LLM optional, offline-safe)."""
    t0 = time.perf_counter()
    con = _connect(paths)
    row = con.execute("SELECT * FROM opportunities WHERE opp_id = ?", (opp_id,)).fetchone()
    con.close()
    if not row:
        return {"ok": False, "error": f"opp_not_found:{opp_id}"}

    opp = dict(row)
    lane = opp["lane"]
    raw: dict[str, Any] = {}
    try:
        raw = json.loads(opp.get("raw_json") or "{}")
    except Exception as _exc:
        _omega_swallow("cashflow_pitch_json", _exc)

    if lane == "algora_github" and raw.get("ref"):
        next_cmd = f"omega bounty solve {raw['ref']} --cloud-test"
    elif lane == "superteam_usdc":
        next_cmd = f"omega ship init ~/projects/st_{opp_id} --stack python"
    elif lane in ("hn_freelance", "remote_contract"):
        next_cmd = f"omega ship init ~/projects/demo_{opp_id} --stack vite-ts"
    else:
        next_cmd = "omega quant-lab polymarket --max-days 14"

    pitch_text = ""
    source = "deterministic_offline"
    if use_llm:
        try:
            from .critic import call_gemini_rest
            prompt = (
                "Write a razor-sharp, zero-fluff, proof-first 120-word pitch or execution attack plan "
                "for a fast solo full-stack/Python/Rust/AI-automation engineer based in GMT+4 (available immediately, "
                "ships working prototypes in 24h with automated tests). Never sound like ChatGPT or beg.\n"
                f"Lane: {lane}\nTitle: {opp['title']}\nURL: {opp['url']}\nSummary: {opp['summary']}\n"
                "Output: 1) 4-sentence direct outreach message OR winning submission angle, 2) 3 concrete proof steps."
            )
            g = call_gemini_rest(prompt, max_tokens=360, temperature=0.3)
            if g and len(g.strip()) > 60:
                pitch_text = g.strip()
                source = "gemini_rest_free"
        except Exception as _exc:
            _omega_swallow("cashflow_pitch_llm", _exc)

    if not pitch_text:
        if lane == "superteam_usdc":
            pitch_text = (
                f"TARGET: {opp['title']} (${opp['payout_usd']:.0f} USDC direct to Solana wallet)\n"
                "1. Pull full rubric & build a minimal working prototype repo with live demo + automated tests.\n"
                "2. Run `omega ship check` + `omega preview <url> --cloud-visual` to prove zero console errors.\n"
                f"3. Submit concise 60-second demo video + repo link + live tx proof 48h before deadline ({opp['deadline_iso'][:10]})."
            )
        elif lane == "algora_github":
            pitch_text = (
                f"TARGET: {opp['title']} ({opp['url']})\n"
                f"1. Run `{next_cmd}` to synthesize surgical diff & run real Ubuntu CI test suite.\n"
                "2. Keep PR minimal, include regression test covering exact bug/feature, post test output.\n"
                f"3. Confirm Georgia-compatible payout rail (`{opp['georgia_rail']}`) before spending >4h."
            )
        else:
            pitch_text = (
                f"Subject: Working prototype for {opp['title'][:60]}\n\n"
                "Saw your post — I build production Python/TypeScript automation, scraping pipelines, AI agents, "
                "and full-stack tools with automated tests. Instead of sending a generic resume, I can ship a "
                "working v1 slice/proof-of-concept within 24 hours so you judge real code first. "
                "Available immediately (GMT+4, overlaps EU/UK/US mornings), fixed-price or milestone sprint. "
                "Want me to send a 5-bullet technical plan or quick demo today?"
            )

    return {
        "ok": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "opp_id": opp_id,
        "lane": lane,
        "title": opp["title"],
        "url": opp["url"],
        "georgia_rail": opp["georgia_rail"],
        "source": source,
        "next_cmd": next_cmd,
        "pitch": pitch_text,
    }


def ingest_cloud_cashflow(radar_data: dict[str, Any], *, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Merge cloud-synced cashflow_radar.json opportunities into local cashflow.db."""
    if not isinstance(radar_data, dict):
        return {"ok": False, "ingested": 0}
    opps = radar_data.get("top_opportunities") or []
    con = _connect(paths)
    now = int(time.time())
    n = 0
    for it in opps:
        if not isinstance(it, dict) or not it.get("opp_id"):
            continue
        con.execute(
            """
            INSERT INTO opportunities(
                opp_id, lane, title, url, payout_usd, est_hours, georgia_rail,
                competition, deadline_iso, ev_score, status, summary, raw_json, first_seen_ts, last_seen_ts
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'discovered', ?, '{}', ?, ?)
            ON CONFLICT(opp_id) DO UPDATE SET
                ev_score = MAX(opportunities.ev_score, excluded.ev_score),
                last_seen_ts = excluded.last_seen_ts
            """,
            (
                str(it["opp_id"]),
                str(it.get("lane") or "hn_freelance"),
                str(it.get("title") or "")[:140],
                str(it.get("url") or ""),
                float(it.get("payout_usd") or 0.0),
                float(it.get("est_hours") or 8.0),
                str(it.get("georgia_rail") or ""),
                int(it.get("competition") or 0),
                str(it.get("deadline_iso") or ""),
                float(it.get("ev_score") or 0.0),
                str(it.get("summary") or ""),
                now,
                now,
            ),
        )
        n += 1
    con.commit()
    con.close()
    cashflow_status(limit=12, write_obsidian=True, paths=paths)
    return {"ok": True, "ingested": n}
