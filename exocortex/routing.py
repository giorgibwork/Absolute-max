#!/usr/bin/env python3
"""routing — free-first model ladder with sparing deep models.

Stdlib-only. OMEGA rule: free engines do the volume; neon/carbon-class engines
are called ONLY at the marked sparing gates (final synthesis, P0 hostile review,
hopelessly vague decrees). Daily budget counters enforce "sparingly" mechanically.

ladder in exocortex.json:
  {"stages": {
     "gather":   ["kilo/kilo-auto/free", "muse-ember-1.1-free", "ai-studio/gemini-flash-free"],
     "compile":  ["muse-ember-1.1-free", "kilo/kilo-auto/free"],
     "build":    ["muse-ember-1.1-free"],
     "synth":    ["agy/gemini-neon"],            # sparing gate
     "review":   ["agy/gemini-carbon"]},         # sparing gate
   "sparing_daily_caps": {"synth": 5, "review": 10}}

Usage:
  routing.py pick gather
  routing.py spend synth            # counts against the daily sparing cap
  routing.py report
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

CONFIG = os.environ.get(
    "OMEGA_EXOCORTEX_CONFIG",
    os.path.expanduser("~/.antigem/omega/exocortex.json"),
)
SPEND = os.environ.get(
    "OMEGA_ROUTING_SPEND",
    os.path.expanduser("~/.antigem/omega/ledger/routing_spend.json"),
)

DEFAULT_LADDER = {
    "stages": {
        "gather": [
            "opencode/deepseek-v4.1-flash-free",
            "opencode/muse-ember-1.1-free",
            "opencode/subq-savant-1.4-free",
            "kilo/kilo-auto/free",
        ],
        "compile": [
            "opencode/muse-ember-1.1-free",
            "opencode/deepseek-v4.1-flash-free",
            "opencode/subq-savant-1.4-free",
        ],
        "build": [
            "opencode/muse-ember-1.1-free",
            "opencode/deepseek-v4.1-flash-free",
            "opencode/subq-savant-1.4-free",
        ],
        "synth": ["agy/gemini-4-neon-xhigh"],
        "review": ["agy/gemini-4-carbon-high"],
    },
    "sparing_daily_caps": {"synth": 5, "review": 10},
}


def _load() -> dict:
    if os.path.exists(CONFIG):
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
        cfg.setdefault("stages", DEFAULT_LADDER["stages"])
        cfg.setdefault("sparing_daily_caps", DEFAULT_LADDER["sparing_daily_caps"])
        return cfg
    return DEFAULT_LADDER


def _today() -> str:
    return time.strftime("%Y-%m-%d")  # local day: caps reset at the user's midnight


def _spend_file() -> dict:
    if os.path.exists(SPEND):
        with open(SPEND, encoding="utf-8") as f:
            data = json.load(f)
        if data.get("day") == _today():
            return data
    return {"day": _today(), "counts": {}}


def pick(stage: str) -> dict:
    cfg = _load()
    engines = cfg["stages"].get(stage)
    if not engines:
        return {"ok": False, "reason": f"unknown stage {stage!r}"}
    caps = cfg.get("sparing_daily_caps", {})
    if stage in caps:
        spend = _spend_file()
        used = spend["counts"].get(stage, 0)
        if used >= caps[stage]:
            return {"ok": False, "reason": f"sparing cap reached for {stage} "
                    f"({used}/{caps[stage]} today) — fall back to a free engine or wait"}
        return {"ok": True, "engine": engines[0], "sparing": True,
                "used_today": used, "cap": caps[stage]}
    return {"ok": True, "engine": engines[0], "sparing": False, "fallbacks": engines[1:]}


def spend(stage: str) -> dict:
    cfg = _load()
    caps = cfg.get("sparing_daily_caps", {})
    data = _spend_file()
    used = data["counts"].get(stage, 0)
    if stage in caps and used >= caps[stage]:
        print(f"CAP REACHED for {stage}: {used}/{caps[stage]} today - call refused",
              file=sys.stderr)
        raise SystemExit(3)
    data["counts"][stage] = used + 1
    os.makedirs(os.path.dirname(SPEND) or ".", exist_ok=True)
    with open(SPEND, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return data


def report() -> dict:
    return {"day": _today(), "spend": _spend_file().get("counts", {}),
            "caps": _load().get("sparing_daily_caps", {})}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pick")
    p.add_argument("stage")
    sub.add_parser("spend").add_argument("stage")
    sub.add_parser("report")
    args = ap.parse_args()
    if args.cmd == "pick":
        print(json.dumps(pick(args.stage)))
    elif args.cmd == "spend":
        print(json.dumps(spend(args.stage)))
    elif args.cmd == "report":
        print(json.dumps(report(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
