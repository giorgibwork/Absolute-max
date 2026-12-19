#!/usr/bin/env python3
"""decree — four words or a voice note in, a queued mission out.

Stdlib-only. Two-stage compile:
  1. Sparring gate (pre-compile): XY-problem + premise check on the RAW intent.
     If the premise looks broken, the mission is queued as TIER-2 with the
     objection attached instead of silently executing a wrong plan.
  2. Compile: goal -> {domain, tier, budget, deadline} via deterministic rule
     heuristics only (no model calls - compile stays free and predictable).

Usage:
  decree.py "perfect armwrestling protocol within my constraints"
  decree.py --voice-file note.txt --domain armwrestling
"""
from __future__ import annotations

import logging
import argparse
import json
import os
import re
import sys

_OMEGA_LOG = logging.getLogger(__name__)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mission_queue  # noqa: E402

CONFIG = os.environ.get(
    "OMEGA_EXOCORTEX_CONFIG",
    os.path.expanduser("~/.antigem/omega/exocortex.json"),
)

DOMAIN_HINTS = {
    "armwrestling": ("tendon", "hook", "wrist", "pronation", "gym", "training",
                     "workout", "biomechanic", "armwrestl"),
    "relocation": ("visa", "ukvi", "relocat", "london", "immigration", "home office"),
    "finance": ("polymarket", "position", "portfolio", "withdraw", "trading", "book"),
    "research": ("research", "find", "source", "papers", "compare", "best"),
    "systems": ("fix", "bug", "build", "install", "deploy", "script", "os", "omega"),
}

PREMISE_TRAPS = (
    (re.compile(r"bypass|captcha.?solv|anti.?bot", re.I),
     "premise asks for anti-bot/captcha bypass — refused scope; propose compliant alternatives"),
    (re.compile(r"(double|triple) my (load|weight|volume)", re.I),
     "premise wants instant load multiplication — tendon/tennis-elbow risk; propose a progressive timeline"),
)


def _classify_domain(text: str) -> str:
    low = text.lower()
    for domain, hints in DOMAIN_HINTS.items():
        if any(h in low for h in hints):
            return domain
    return "general"


def _guess_tier(text: str, forced: int = None) -> int:
    if forced is not None:
        return forced
    low = text.lower()
    if any(w in low for w in ("send", "pay", "withdraw", "trade", "buy", "publish", "delete")):
        return 1  # outward/irreversible words -> one-tap
    return 0


def _guess_budget(text: str) -> int:
    mins = re.search(r"(\d{1,3})\s*(?:minute|min)s?", text, re.I)
    if mins:
        return max(5, min(480, int(mins.group(1))))
    if len(text) < 20:
        return 30   # vague decrees get a SMALLER budget: fail fast, ask smart
    if any(w in text.lower() for w in ("research", "everything", "deep", "comprehensive")):
        return 180
    return 60


def spar(raw: str) -> list:
    """Return list of premise objections (empty = clean)."""
    objections = []
    for pattern, message in PREMISE_TRAPS:
        if pattern.search(raw):
            objections.append(message)
    # XY smell: 'make me a script that X' without a stated goal
    if re.search(r"^(make|write|build) (me )?(a |the )?(script|tool|file)", raw.strip(), re.I) \
            and not re.search(r"\b(so|because|for|to)\b", raw, re.I):
        objections.append("possible XY problem: a script was requested without a stated goal — "
                          "ask what outcome the script is for before building")
    return objections


def compile_decree(raw: str, tier: int = None, domain: str = None,
                   source: str = "chat") -> dict:
    objections = spar(raw)
    mission = mission_queue.add(
        goal=raw.strip(),
        tier=2 if objections else _guess_tier(raw, tier),
        domain=domain or _classify_domain(raw),
        budget_minutes=_guess_budget(raw),
        source=source,
    )
    if objections:
        mission_queue.set_status(
            mission["id"], "escalated",
            note="PREMISE OBJECTIONS: " + " | ".join(objections))
    context = []
    try:
        import memory_door
        probe = " ".join(re.findall(r"\w+", raw))[:240]
        context = [h.get("snippet", "")[:600] for h in memory_door.search(probe, limit=10)]
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at decree.py:109: %s", type(_exc).__name__, _exc)
    pack = None
    try:
        import packs
        pack = packs.match(raw)
        context.extend(packs.rails_text(pack))
    except Exception as _exc:
        _OMEGA_LOG.debug("suppressed %s at decree.py:116: %s", type(_exc).__name__, _exc)
    fields = {"context": context}
    if pack:
        fields["pack"] = pack["name"]
        if mission.get("tier", 0) < pack.get("tier_floor", 0):
            fields["tier"] = pack["tier_floor"]
            mission_queue.set_status(
                mission["id"], "escalated",
                note=f"pack {pack['name']} requires tier>={pack['tier_floor']} - awaiting tap")
            mission["status"] = "escalated"
    mission_queue.update(mission["id"], fields)
    mission.update(fields)
    mission["premise_objections"] = objections
    return mission


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("text", nargs="?")
    ap.add_argument("--voice-file")
    ap.add_argument("--tier", type=int, choices=(0, 1, 2))
    ap.add_argument("--domain")
    ap.add_argument("--source", default="chat")
    args = ap.parse_args()
    raw = args.text
    if args.voice_file:
        with open(os.path.expanduser(args.voice_file), encoding="utf-8") as f:
            raw = f.read()
    if not raw:
        print("nothing to compile", file=sys.stderr)
        return 2
    mission = compile_decree(raw, args.tier, args.domain, args.source)
    print(json.dumps(mission, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
