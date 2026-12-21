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
import copy
import importlib
import importlib.util
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _io_safety  # noqa: E402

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
        "orchestrate": ["agy/gemini-4-neon-high"],
        "synth": ["agy/gemini-4-neon-high"],
        "review": ["agy/gemini-4-carbon-high"],
    },
    "sparing_daily_caps": {"orchestrate": 25, "synth": 5, "review": 10},
}


def _load() -> dict:
    cfg = _io_safety.safe_json_load(CONFIG, DEFAULT_LADDER, dict)
    if not isinstance(cfg.get("stages"), dict):
        cfg["stages"] = copy.deepcopy(DEFAULT_LADDER["stages"])
    else:
        for _k, _v in DEFAULT_LADDER["stages"].items():
            cfg["stages"].setdefault(_k, list(_v))
    if not isinstance(cfg.get("sparing_daily_caps"), dict):
        cfg["sparing_daily_caps"] = dict(DEFAULT_LADDER["sparing_daily_caps"])
    else:
        for _k, _v in DEFAULT_LADDER["sparing_daily_caps"].items():
            cfg["sparing_daily_caps"].setdefault(_k, _v)
    return cfg


_VIBE_MODULE = None


def _load_vibe_shield():
    global _VIBE_MODULE
    if _VIBE_MODULE is not None:
        return _VIBE_MODULE
    try:
        _VIBE_MODULE = importlib.import_module("vibe_shield")
        return _VIBE_MODULE
    except Exception:
        try:
            _VIBE_MODULE = importlib.import_module("exocortex.vibe_shield")
            return _VIBE_MODULE
        except Exception:
            sibling = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vibe_shield.py")
            if os.path.exists(sibling):
                spec = importlib.util.spec_from_file_location("_routing_vibe_shield", sibling)
                if spec is not None and spec.loader is not None:
                    module = importlib.util.module_from_spec(spec)
                    sys.modules["_routing_vibe_shield"] = module
                    spec.loader.exec_module(module)
                    _VIBE_MODULE = module
                    return module
    return None


def _quota_shield() -> dict:
    """Hard 5% floor check for sparing stages; unavailable shield denies sparing."""
    try:
        module = _load_vibe_shield()
        if module is not None and hasattr(module, "check_quota_floor"):
            result = module.check_quota_floor(floor_pct=5.0)
            if isinstance(result, dict):
                return result
    except Exception:
        return {"allow_sparing_neon": False, "action": "DENY_NEON_SHIELD_UNAVAILABLE"}
    return {"allow_sparing_neon": False, "action": "DENY_NEON_SHIELD_UNAVAILABLE"}


def _today() -> str:
    return time.strftime("%Y-%m-%d")  # local day: caps reset at the user's midnight


def _organism_module():
    try:
        from omega_core import organism
        return organism
    except Exception:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if root not in sys.path:
            sys.path.insert(0, root)
        from omega_core import organism
        return organism


def _spend_file() -> dict:
    data = _io_safety.safe_json_load(SPEND, {}, dict)
    if data.get("day") == _today() and isinstance(data.get("counts"), dict):
        return data
    return {"day": _today(), "counts": {}}


def pick(stage: str, *, paths=None) -> dict:
    if stage in ("orchestrate", "synth", "review"):
        quota = _quota_shield()
        if not quota.get("allow_sparing_neon", False):
            return {"ok": True, "engine": "opencode/deepseek-v4.1-flash-free",
                    "sparing": False, "quota_shield_triggered": True,
                    "min_remaining_pct": quota.get("min_remaining_pct"),
                    "action": quota.get("action", "FORCE_FREE_POOL")}
    cfg = _load()
    engines = list(cfg["stages"].get(stage) or [])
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
    priors = {}
    try:
        priors = _organism_module().priors_for("exocortex", engines, paths=paths)
        engines = sorted(
            engines,
            key=lambda engine: float((priors.get(engine) or {}).get("utility") or 0.5),
            reverse=True,
        )
    except Exception:
        priors = {}
    return {"ok": True, "engine": engines[0], "sparing": False, "fallbacks": engines[1:],
            "organism_priors": priors}


def spend(stage: str) -> dict:
    if stage in ("orchestrate", "synth", "review"):
        quota = _quota_shield()
        if not quota.get("allow_sparing_neon", False):
            print(f"QUOTA FLOOR for {stage}: {quota.get('min_remaining_pct')}% remaining "
                  f"<= 5.0% - sparing Neon/Carbon refused, use free pool",
                  file=sys.stderr)
            raise SystemExit(3)
    cfg = _load()
    caps = cfg.get("sparing_daily_caps", {})
    data = _spend_file()
    used = data["counts"].get(stage, 0)
    if stage in caps and used >= caps[stage]:
        print(f"CAP REACHED for {stage}: {used}/{caps[stage]} today - call refused",
              file=sys.stderr)
        raise SystemExit(3)
    data["counts"][stage] = used + 1
    _io_safety.atomic_json_save(SPEND, data)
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
