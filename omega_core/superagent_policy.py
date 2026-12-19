"""DeepSeek Super-Agent (dsh-superagent) Policy & Code-First Event Gate.

Implements:
- Three accept modes per rule: `off`, `observe` (default: logs `would_accept`
  without acting), and `auto` (executes silently).
- Explicit vs. Inferred request separation (explicit user requests bypass
  `observe`; inferred/proactive triggers require an active versioned rule).
- Versioned policy file (`superagent_policy.json`) so weakening/revoking a rule
  immediately invalidates pending tickets.
- Code-first fast event filter (`filter_events`) so noise never wakes an LLM.
"""
from __future__ import annotations

import json
from omega_core import fast_json
import os
import re
import time
from typing import Any

from omega_core import OmegaPaths, atomic_json_write, ensure_dirs, get_paths

VALID_MODES = ("off", "observe", "auto")

DEFAULT_RULES: dict[str, dict[str, Any]] = {
    "watchdog_recover": {
        "mode": "observe",
        "version": 1,
        "description": "Restart stalled omega-bg workers automatically",
        "allow_bots": False,
    },
    "deal_scout": {
        "mode": "observe",
        "version": 1,
        "description": "Proactive price/deal alerts from background scouts",
        "allow_bots": False,
    },
    "repo_autofix": {
        "mode": "observe",
        "version": 1,
        "description": "Proactive lint/test autofix from CI or file-change triggers",
        "allow_bots": False,
    },
    "vault_triage": {
        "mode": "observe",
        "version": 1,
        "description": "Proactive inbox/vault triage and reminder surfacing",
        "allow_bots": False,
    },
}


def policy_path(paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(p.omega_home, "superagent_policy.json")


def observe_log_path(paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(p.omega_home, "superagent_observe.jsonl")


def load_policy(paths: OmegaPaths | None = None) -> dict[str, Any]:
    path = policy_path(paths)
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("rules"), dict):
                merged = dict(DEFAULT_RULES)
                merged.update(data["rules"])
                data["rules"] = merged
                return data
        except (OSError, json.JSONDecodeError):
            pass
    return {
        "policy_version": 1,
        "updated_at": int(time.time()),
        "rules": {k: dict(v) for k, v in DEFAULT_RULES.items()},
    }


def save_policy(policy: dict[str, Any], paths: OmegaPaths | None = None) -> str:
    path = policy_path(paths)
    policy["updated_at"] = int(time.time())
    atomic_json_write(path, policy, indent=2)
    return path


def set_rule_mode(
    rule: str,
    mode: str,
    *,
    description: str | None = None,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    if mode not in VALID_MODES:
        raise ValueError(f"Invalid mode {mode!r}; expected one of {VALID_MODES}")
    pol = load_policy(paths)
    rules = pol.setdefault("rules", {})
    cur = dict(rules.get(rule) or {"mode": "observe", "version": 0, "description": "", "allow_bots": False})
    cur["mode"] = mode
    cur["version"] = int(cur.get("version", 0)) + 1
    if description is not None:
        cur["description"] = description
    rules[rule] = cur
    pol["policy_version"] = int(pol.get("policy_version", 1)) + 1
    save_policy(pol, paths)
    return {"rule": rule, "mode": mode, "rule_version": cur["version"], "policy_version": pol["policy_version"]}


def _append_observe(entry: dict[str, Any], paths: OmegaPaths | None = None) -> None:
    path = observe_log_path(paths)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(fast_json.dumps(entry, ensure_ascii=False) + "\n")


def evaluate_trigger(
    rule: str,
    *,
    source: str = "inferred",
    is_bot: bool = False,
    summary: str = "",
    payload: dict[str, Any] | None = None,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Decide whether a trigger may execute (`execute`), only log (`would_accept`), or drop (`deny`).

    - `source == "explicit"` from a non-bot user always executes.
    - Bots can never issue an `explicit` request (downgraded to `inferred`).
    - `inferred` triggers obey the rule's `off | observe | auto` mode.
    """
    pol = load_policy(paths)
    rule_cfg = pol.get("rules", {}).get(rule)
    eff_source = "inferred" if is_bot else source

    if eff_source == "explicit":
        return {
            "decision": "execute",
            "reason": "explicit_user_request",
            "rule": rule,
            "policy_version": pol.get("policy_version", 1),
            "rule_version": int((rule_cfg or {}).get("version", 0)),
        }

    if not rule_cfg:
        return {
            "decision": "deny",
            "reason": "unknown_rule",
            "rule": rule,
            "policy_version": pol.get("policy_version", 1),
            "rule_version": 0,
        }

    if is_bot and not rule_cfg.get("allow_bots", False):
        return {
            "decision": "deny",
            "reason": "bot_not_allowed",
            "rule": rule,
            "policy_version": pol.get("policy_version", 1),
            "rule_version": int(rule_cfg.get("version", 1)),
        }

    mode = str(rule_cfg.get("mode", "observe"))
    res = {
        "rule": rule,
        "mode": mode,
        "policy_version": pol.get("policy_version", 1),
        "rule_version": int(rule_cfg.get("version", 1)),
    }
    if mode == "off":
        res["decision"] = "deny"
        res["reason"] = "rule_off"
        return res
    if mode == "observe":
        res["decision"] = "would_accept"
        res["reason"] = "observe_mode_shadow_logged"
        _append_observe(
            {
                "ts": int(time.time()),
                "rule": rule,
                "rule_version": res["rule_version"],
                "policy_version": res["policy_version"],
                "decision": "would_accept",
                "is_bot": is_bot,
                "summary": summary,
                "payload": payload or {},
            },
            paths,
        )
        return res
    res["decision"] = "execute"
    res["reason"] = "rule_auto"
    return res


def is_ticket_still_valid(rule: str, accepted_rule_version: int, *, paths: OmegaPaths | None = None) -> bool:
    """Return False if a rule was turned off/weakened or updated since a ticket was accepted."""
    pol = load_policy(paths)
    cfg = pol.get("rules", {}).get(rule)
    if not cfg or cfg.get("mode") != "auto":
        return False
    return int(cfg.get("version", 0)) == int(accepted_rule_version)


def filter_events(
    events: list[dict[str, Any]],
    *,
    drop_patterns: tuple[str, ...] = (r"\bheartbeat\b", r"\bkeepalive\b", r"^ping$", r"\bdependabot\b"),
    require_non_empty_field: str = "text",
) -> tuple[list[dict[str, Any]], int]:
    """Code-first event filter: drops noise before any LLM call happens.

    Returns (passed_events, dropped_count).
    """
    compiled = [re.compile(p, re.IGNORECASE) for p in drop_patterns]
    passed: list[dict[str, Any]] = []
    dropped = 0
    for ev in events:
        if not isinstance(ev, dict):
            dropped += 1
            continue
        if ev.get("ignore") or ev.get("noise"):
            dropped += 1
            continue
        val = str(ev.get(require_non_empty_field, "") or "").strip()
        if not val:
            dropped += 1
            continue
        if any(rx.search(val) for rx in compiled):
            dropped += 1
            continue
        passed.append(ev)
    return passed, dropped


def read_observe_log(*, tail: int = 20, paths: OmegaPaths | None = None) -> list[dict[str, Any]]:
    path = observe_log_path(paths)
    if not os.path.isfile(path):
        return []
    out: list[dict[str, Any]] = []
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.readlines()[-tail:]
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            out.append(fast_json.loads(line))
        except json.JSONDecodeError:
            continue
    return out
