#!/usr/bin/env python3
"""deadline_sync — F4 calendar/deadline hook into mission_queue.

Scans Today.md and GOALS.md for real dated action items / deadlines (YYYY-MM-DD
or "Dec 15" / "Dec 22"), deduplicates by stable key, and upserts them into
OMEGA_QUEUE so overdue and critical real-life deadlines show directly on
Mission Queue and ACTION_QUEUE.md.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mission_queue  # noqa: E402
import packs  # noqa: E402

DEFAULT_SOURCES = (
    "/sdcard/Documents/OmegaVault/Today.md",
    os.path.expanduser("~/projects/GOALS.md"),
)

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_ISO_RX = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
_MD_RX = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{1,2})(?:,?\s*(20\d{2}))?\b", re.I)


def extract_deadline_iso(line: str, default_year: int = 2026) -> str | None:
    m = _ISO_RX.search(line)
    if m:
        return m.group(1)
    m2 = _MD_RX.search(line)
    if m2:
        mon = _MONTHS[m2.group(1).lower()[:3]]
        day = int(m2.group(2))
        yr = int(m2.group(3)) if m2.group(3) else default_year
        try:
            return _dt.date(yr, mon, day).isoformat()
        except ValueError:
            return None
    return None


def parse_deadline_items(paths: list[str] | tuple[str, ...] = DEFAULT_SOURCES, default_year: int = 2026) -> list[dict]:
    items: list[dict] = []
    seen_keys: set[str] = set()
    for path in paths:
        if not path or not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8", errors="replace") as f:
            for raw in f:
                line = raw.strip()
                if not line:
                    continue
                is_checkbox = line.startswith("- [ ]")
                is_alert = any(tag in line for tag in ("[OVERDUE]", "[CRITICAL]", "Refund open item"))
                if not (is_checkbox or is_alert):
                    continue
                dl = extract_deadline_iso(line, default_year=default_year)
                if not dl:
                    continue
                clean = re.sub(r"^- \[ \]\s*", "", line)
                clean = re.sub(r"^-\s*`\[(?:OVERDUE|CRITICAL)\]`\s*\*\*20\d{2}-\d{2}-\d{2}\*\*\s*\([^)]*\)\s*[—-]\s*-?\s*", "", clean)
                clean = clean.strip(" -")
                if len(clean) < 10:
                    continue
                # Collapse near-duplicates by normalized title prefix + deadline
                norm = re.sub(r"[^a-z0-9]+", " ", clean.lower()).strip()[:48]
                key = hashlib.sha256(f"{dl}|{norm}".encode()).hexdigest()[:12]
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                pack = packs.match(clean)
                tier = max(1, int(pack.get("tier_floor", 0)))
                items.append({
                    "deadline_key": key,
                    "goal": clean[:160],
                    "deadline": dl,
                    "domain": pack.get("name", "general"),
                    "tier": tier,
                    "source_file": os.path.basename(path),
                })
    return items


def sync_deadlines(
    sources: list[str] | tuple[str, ...] = DEFAULT_SOURCES,
    today: _dt.date | None = None,
) -> dict:
    today = today or _dt.date.today()
    extracted = parse_deadline_items(sources, default_year=today.year)
    missions = mission_queue._load()
    by_key = {m.get("deadline_key"): m for m in missions if m.get("deadline_key")}
    by_norm = {
        (m.get("deadline"), re.sub(r"[^a-z0-9]+", " ", m.get("goal", "").lower()).strip()[:40]): m
        for m in missions
    }
    added = 0
    updated = 0
    overdue = 0
    for item in extracted:
        dl_date = _dt.date.fromisoformat(item["deadline"])
        days_left = (dl_date - today).days
        if days_left < 0:
            overdue += 1
        norm_pair = (item["deadline"], re.sub(r"[^a-z0-9]+", " ", item["goal"].lower()).strip()[:40])
        existing = by_key.get(item["deadline_key"]) or by_norm.get(norm_pair)
        if existing:
            if existing.get("deadline") != item["deadline"]:
                existing["deadline"] = item["deadline"]
                updated += 1
            continue
        m = mission_queue.add(
            goal=item["goal"],
            tier=item["tier"],
            domain=item["domain"],
            budget_minutes=60,
            deadline=item["deadline"],
            source=f"deadline:{item['source_file']}",
        )
        mission_queue.update(m["id"], {"deadline_key": item["deadline_key"]})
        added += 1
    if added or updated:
        mission_queue.render_action_queue()
    return {
        "ok": True,
        "scanned": len(extracted),
        "added": added,
        "updated": updated,
        "overdue": overdue,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Sync Today.md & GOALS.md deadlines into OMEGA mission queue")
    ap.add_argument("--source", action="append", help="Override markdown source file(s)")
    args = ap.parse_args()
    sources = args.source if args.source else DEFAULT_SOURCES
    print(json.dumps(sync_deadlines(sources), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
