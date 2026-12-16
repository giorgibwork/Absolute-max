#!/usr/bin/env python3
"""packs — the general-purpose scenario layer. Any want, any domain, right rails.

A pack = domain keywords + tier policy + hard rails + source policy + deliverable
shape. decree attaches the best pack to every mission and injects its rails into
the mission context so the executing model cannot miss the constraints of the
scenario it is operating in.

Usage:
  packs.py list
  packs.py match "<want text>"
  packs.py show <name>
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _io_safety  # noqa: E402

PACKS_FILE = os.environ.get(
    "OMEGA_PACKS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "packs.json")
)


_FALLBACK_PACKS = [{"name": "general", "keywords": [], "tier": 0, "hard_rails": []}]


def load() -> list:
    data = _io_safety.safe_json_load(PACKS_FILE, {}, dict)
    packs = data.get("packs")
    if isinstance(packs, list) and packs:
        valid = [p for p in packs if isinstance(p, dict) and "keywords" in p and "name" in p]
        if valid:
            return valid
    return [dict(p) for p in _FALLBACK_PACKS]


def match(text: str) -> dict:
    """Best pack by keyword hits; 'general' is the fallback."""
    low = text.lower()
    words = set(re.findall(r"[a-z]+", low))
    best, best_score = None, 0
    general = None
    for pack in load():
        if not pack["keywords"]:
            general = pack
            continue
        score = 0
        for kw in pack["keywords"]:
            if " " in kw:                      # phrase hit: more specific, weighted double
                score += 2 if kw in low else 0
            elif any(w.startswith(kw) for w in words):  # word-level stems only (no substrings)
                score += 1
        if score > best_score:
            best, best_score = pack, score
    return best or general


def rails_text(pack: dict) -> list:
    """Rails formatted for mission context injection."""
    return [f"PACK {pack['name']} RAIL: {r}" for r in pack["hard_rails"]]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_m = sub.add_parser("match")
    p_m.add_argument("text")
    p_s = sub.add_parser("show")
    p_s.add_argument("name")
    args = ap.parse_args()

    if args.cmd == "list":
        for p in load():
            print(f"{p['name']:<16} tier_floor={p['tier_floor']}  rails={len(p['hard_rails'])}  "
                  f"kw={len(p['keywords'])}")
        return 0
    if args.cmd == "match":
        print(json.dumps(match(args.text), indent=2))
        return 0
    if args.cmd == "show":
        for p in load():
            if p["name"] == args.name:
                print(json.dumps(p, indent=2))
                return 0
        print(f"no pack named {args.name!r}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    import sys
    raise SystemExit(main())
