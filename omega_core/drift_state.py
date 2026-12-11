"""Model-drift demotion state — LEAF module (stdlib only, zero omega_core imports).

Lives in its own module so ``free_compute`` can read demotions without
importing ``model_drift`` (which itself imports ``free_compute`` to probe
models). One-directional edges only: model_drift -> free_compute -> drift_state.
Keeping this leaf is what keeps the zero-circular-imports invariant true.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any


def _state_dir() -> str:
    base = os.environ.get("OMEGA_HOME") or os.path.join(os.path.expanduser("~"), ".antigem")
    return os.path.join(base, "state")


def demotions_path() -> str:
    return os.path.join(_state_dir(), "model_drift_demotions.json")


def _atomic_write_json(path: str, obj: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def active_demotions(now: int | None = None) -> dict[str, dict[str, Any]]:
    """Demotions not yet expired. Empty dict when no state file exists."""
    now = int(now if now is not None else time.time())
    try:
        with open(demotions_path(), "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(state, dict):
        return {}
    dem = state.get("demotions")
    if not isinstance(dem, dict):
        return {}
    return {m: v for m, v in dem.items() if isinstance(v, dict) and int(v.get("until") or 0) > now}


def demote_model(model: str, reason: str, *, dims: list[str] | None = None, deltas: dict[str, float] | None = None, hard_fail: bool = False, ttl: int | None = None) -> dict[str, Any]:
    ttl = int(ttl if ttl is not None else os.environ.get("OMEGA_DRIFT_TTL_S") or 86400)
    now = int(time.time())
    try:
        with open(demotions_path(), "r", encoding="utf-8") as f:
            state = json.load(f)
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}
    dem = state.get("demotions")
    if not isinstance(dem, dict):
        dem = {}
    entry = {
        "model": model,
        "reason": reason[:200],
        "dims": dims or [],
        "deltas": deltas or {},
        "hard_fail": bool(hard_fail),
        "at": now,
        "until": now + ttl,
    }
    dem[model] = entry
    state["demotions"] = dem
    _atomic_write_json(demotions_path(), state)
    return entry


def restore_model(model: str) -> bool:
    """Remove a demotion. Returns True when one existed."""
    try:
        with open(demotions_path(), "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return False
    dem = state.get("demotions")
    if not isinstance(dem, dict) or model not in dem:
        return False
    del dem[model]
    state["demotions"] = dem
    _atomic_write_json(demotions_path(), state)
    return True
