"""5-Outcome Cedar-Style Policy Decision Point (PDP) for OMEGA APEX.

Pure-stdlib zero-C-extension implementation (bypasses Android Python 3.14 broken
`cryptography` C-extension) delivering all 5 agentsec-agentpolicy outcomes:
  1. allow       - proceed normally
  2. deny        - hard deterministic block (secret exfiltration, forbidden targets)
  3. ask         - require explicit user confirmation (irreversible/destructive ops)
  4. rate-limit  - throttle runaway tool loops (per-session sliding window)
  5. redact      - scrub leaked API keys, tokens, PEM blocks, and PII from outputs
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from omega_core import OmegaPaths, atomic_json_write, get_paths

VALID_OUTCOMES = ("allow", "deny", "ask", "rate-limit", "redact")

_SECRET_PATH_RX = re.compile(
    r"(?:^|[\s'\"=/])(?:\.mcp_secret|\.omega_env|opencode/service\.json|id_rsa|id_ed25519|\.aws/credentials|\.netrc)(?:$|[\s'\"/:])",
    re.IGNORECASE,
)
_DESTRUCTIVE_ASK_RX = re.compile(
    r"\b(?:git\s+push\s+(?:--force|-f)\b|git\s+reset\s+--hard\s+origin|rm\s+-rf\s+(?:/|~|\$HOME)\b)",
    re.IGNORECASE,
)

# High-precision secret/token redaction patterns (ordered most-specific first)
_REDACT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("pem_private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----")),
    ("openrouter_key", re.compile(r"\bsk-or-v1-[A-Za-z0-9]{20,}\b")),
    ("openai_anthropic_key", re.compile(r"\bsk-(?:proj-|ant-api\d+-)?[A-Za-z0-9_-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{25,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{15,}\b")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\b")),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{28,}\b")),
]


@dataclass(frozen=True)
class PolicyDecision:
    outcome: str  # allow | deny | ask | rate-limit | redact
    rule_id: str
    reason: str
    retry_after_sec: float = 0.0
    redacted_count: int = 0
    categories: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["categories"] = list(self.categories)
        return d


def _rates_path(paths: OmegaPaths | None = None) -> Path:
    p = paths or get_paths()
    return Path(p.state_dir) / "pdp_rates.json"


def _stats_path(paths: OmegaPaths | None = None) -> Path:
    p = paths or get_paths()
    return Path(p.state_dir) / "pdp_stats.json"


def _bump_stat(outcome: str, *, paths: OmegaPaths | None = None) -> None:
    try:
        sp = _stats_path(paths)
        data: dict[str, Any] = {"counts": {}, "last_ts": 0}
        if sp.is_file():
            loaded = json.loads(sp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data.update(loaded)
        counts = dict(data.get("counts") or {})
        counts[outcome] = int(counts.get(outcome, 0)) + 1
        data["counts"] = counts
        data["last_ts"] = int(time.time())
        atomic_json_write(str(sp), data)
    except Exception:
        pass


def evaluate_tool_policy(
    conv_id: str,
    tool_name: str,
    args: dict[str, Any] | None = None,
    *,
    window_sec: float = 60.0,
    max_calls_per_window: int = 60,
    max_same_call_per_window: int = 10,
    paths: OmegaPaths | None = None,
    now_ts: float | None = None,
) -> PolicyDecision:
    """Evaluate PreToolUse call against the 5-outcome Cedar-style PDP."""
    tool = str(tool_name or "").strip()
    args_d = args if isinstance(args, dict) else {}
    now = float(now_ts if now_ts is not None else time.time())
    cid = re.sub(r"[^a-zA-Z0-9_-]", "", str(conv_id or "default"))[:48] or "default"

    # Extract text surface for deterministic policy matching
    surface = " ".join(
        str(args_d.get(k) or "")
        for k in ("CommandLine", "command", "cmd", "Path", "TargetFile", "AbsolutePath", "file_path", "rel_path", "path")
    ).strip()

    # 1. DENY: direct secret-file access/exfiltration
    if surface and _SECRET_PATH_RX.search(surface):
        _bump_stat("deny", paths=paths)
        return PolicyDecision(
            outcome="deny",
            rule_id="PDP_SECRET_FILE_DENY",
            reason="Blocked by Policy PDP: direct access to protected secret/credential file is forbidden.",
        )

    # 2. ASK: irreversible destructive git/filesystem commands
    if surface and _DESTRUCTIVE_ASK_RX.search(surface):
        _bump_stat("ask", paths=paths)
        return PolicyDecision(
            outcome="ask",
            rule_id="PDP_DESTRUCTIVE_ASK",
            reason="Policy PDP requires explicit confirmation for destructive/irreversible command.",
        )

    # 3. RATE-LIMIT: sliding-window runaway loop throttle
    sig_raw = f"{tool}:{surface[:240]}"
    sig = hashlib.sha256(sig_raw.encode("utf-8", "replace")).hexdigest()[:12]
    rp = _rates_path(paths)
    state: dict[str, Any] = {}
    if rp.is_file():
        try:
            loaded = json.loads(rp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state = loaded
        except Exception:
            state = {}

    cutoff = now - float(window_sec)
    events = [
        e for e in (state.get(cid) or [])
        if isinstance(e, dict) and float(e.get("ts", 0.0)) >= cutoff
    ]
    same_count = sum(1 for e in events if e.get("sig") == sig)
    total_count = len(events)

    if same_count >= max_same_call_per_window:
        retry = max(1.0, round(window_sec - (now - float(events[0]["ts"])), 1)) if events else float(window_sec)
        _bump_stat("rate-limit", paths=paths)
        return PolicyDecision(
            outcome="rate-limit",
            rule_id="PDP_LOOP_RATE_LIMIT",
            reason=f"Policy PDP rate-limit: identical call '{tool}' repeated {same_count}x in {int(window_sec)}s (retry in {retry}s).",
            retry_after_sec=retry,
        )

    if total_count >= max_calls_per_window:
        retry = max(1.0, round(window_sec - (now - float(events[0]["ts"])), 1)) if events else float(window_sec)
        _bump_stat("rate-limit", paths=paths)
        return PolicyDecision(
            outcome="rate-limit",
            rule_id="PDP_BURST_RATE_LIMIT",
            reason=f"Policy PDP rate-limit: {total_count} tool calls in {int(window_sec)}s burst window (retry in {retry}s).",
            retry_after_sec=retry,
        )

    events.append({"ts": now, "sig": sig, "tool": tool})
    state[cid] = events[-120:]
    # Keep state file bounded across conversations
    if len(state) > 25:
        for k in list(state.keys())[:-25]:
            state.pop(k, None)
    try:
        os.makedirs(rp.parent, exist_ok=True)
        atomic_json_write(str(rp), state)
    except Exception:
        pass

    return PolicyDecision(outcome="allow", rule_id="PDP_ALLOW", reason="Allowed by Policy PDP.")


def redact_tool_output(text: str, *, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Scrub leaked secrets/tokens from tool output and return outcome='redact' when modified."""
    raw = str(text or "")
    if not raw:
        return {"outcome": "allow", "redacted_count": 0, "categories": [], "text": raw}

    scrubbed = raw
    total = 0
    cats: list[str] = []
    for cat, rx in _REDACT_PATTERNS:
        scrubbed, n = rx.subn(f"[REDACTED:{cat.upper()}]", scrubbed)
        if n > 0:
            total += n
            cats.append(cat)

    if total > 0:
        _bump_stat("redact", paths=paths)
        return {
            "outcome": "redact",
            "rule_id": "PDP_SECRET_REDACT",
            "redacted_count": total,
            "categories": cats,
            "text": scrubbed,
        }
    return {"outcome": "allow", "rule_id": "PDP_OUTPUT_CLEAN", "redacted_count": 0, "categories": [], "text": raw}


def pdp_status(*, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Return current Policy PDP capabilities and lifetime outcome counts."""
    sp = _stats_path(paths)
    counts: dict[str, int] = {}
    last_ts = 0
    if sp.is_file():
        try:
            data = json.loads(sp.read_text(encoding="utf-8"))
            counts = dict(data.get("counts") or {})
            last_ts = int(data.get("last_ts") or 0)
        except Exception:
            pass
    return {
        "ok": True,
        "engine": "omega_policy_pdp_v1",
        "outcomes": list(VALID_OUTCOMES),
        "redaction_patterns": len(_REDACT_PATTERNS),
        "counts": counts,
        "last_ts": last_ts,
    }
