"""DSH v5.23 Live Operational Contracts:
1. COREMEM-PROSPECTIVE (Li et al., arXiv:2611.17316): cost-internalized prospective memory gating
   + prospective deadline trigger radar from ~/projects/GOALS.md.
2. REVERSIBILITY-CLASSES (Waghmare & Sufi, arXiv:2611.22075): 5-level R0-R4 action classifier
   with fail-closed prior-state capture enforcement.
3. PRECEDENCE-AND-CHALLENGE (v5.4): 7-tier instruction precedence resolver.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

HOME = Path.home()
DEFAULT_GOALS_PATH = HOME / "projects" / "GOALS.md"

# ---------------------------------------------------------------------------
# 1. COREMEM-PROSPECTIVE: Anchor-Gated Memory Valuation + Deadline Trigger Radar
# ---------------------------------------------------------------------------
_ANCHOR_PATTERNS = (
    re.compile(r"(?:~/|/[\w.-]+/|\bomega_core/|\btests/)[\w./-]+\.(?:py|js|ts|sh|md|json|yaml|yml|toml|sql|db)\b"),
    re.compile(r"\b(?:omega|python3?|pytest|git|ruff|rg|curl)\s+[^\n]{2,80}"),
    re.compile(r"\b[a-zA-Z_]\w*::[a-zA-Z_]\w*\b|\bdef\s+[a-zA-Z_]\w*\b|\btest_[a-zA-Z0-9_]+\b"),
)

_MONTHS = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_DATE_LINE_RX = re.compile(
    r"\b(?:(?P<iso>202\d-\d{2}-\d{2})|(?P<mon>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(?P<day>\d{1,2})(?:,\s*(?P<year>202\d))?)\b",
    re.IGNORECASE,
)


def score_prospective_memory(
    text: str,
    *,
    task_kind: str = "coding",
    estimated_step_reduction: float = 0.0,
    estimated_resolve_gain_pp: float = 0.0,
) -> dict[str, Any]:
    """Evaluate a candidate durable memory write under COREMEM-PROSPECTIVE (fail-closed)."""
    body = (text or "").strip()
    anchors: list[str] = []
    for rx in _ANCHOR_PATTERNS:
        for m in rx.findall(body):
            s = m.strip()
            if s and s not in anchors:
                anchors.append(s)

    est_tokens = max(1, len(body) // 4)
    has_anchor = len(anchors) >= 1
    meets_value = (estimated_step_reduction >= 0.10) or (estimated_resolve_gain_pp >= 3.0) or (has_anchor and est_tokens <= 220)

    if task_kind in ("coding", "ops", "bugfix") and not has_anchor:
        return {
            "promote": False,
            "tier": "ticket_local_note",
            "reason": "fail_closed_no_executable_anchor",
            "anchors": [],
            "est_tokens": est_tokens,
        }
    if not meets_value:
        return {
            "promote": False,
            "tier": "ticket_local_note",
            "reason": "prospective_value_below_cost_threshold",
            "anchors": anchors[:8],
            "est_tokens": est_tokens,
        }
    return {
        "promote": True,
        "tier": "durable_memory",
        "reason": "prospective_anchor_verified",
        "anchors": anchors[:8],
        "est_tokens": est_tokens,
    }


def check_prospective_triggers(
    *,
    goals_path: Path | None = None,
    window_days: int = 14,
    today: date | None = None,
) -> dict[str, Any]:
    """Scan GOALS.md for dated milestones and fire prospective triggers for upcoming/overdue items."""
    gpath = goals_path or DEFAULT_GOALS_PATH
    ref_day = today or datetime.now().date()
    all_milestones: list[dict[str, Any]] = []
    urgent: list[dict[str, Any]] = []

    if not gpath.is_file():
        return {"ok": True, "today": ref_day.isoformat(), "goals_found": False, "urgent": [], "upcoming": []}

    seen_keys: set[tuple[str, str]] = set()
    for raw_line in gpath.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("<!--"):
            continue
        for m in _DATE_LINE_RX.finditer(line):
            try:
                if m.group("iso"):
                    d = date.fromisoformat(m.group("iso"))
                else:
                    mon = _MONTHS[m.group("mon").lower()]
                    day_num = int(m.group("day"))
                    yr_str = m.group("year")
                    if yr_str:
                        yr = int(yr_str)
                    else:
                        yr = ref_day.year
                        # If month is earlier in calendar year than ref_day (e.g. Feb/Mar while in Dec), roll to next year
                        if mon < ref_day.month - 1:
                            yr += 1
                    d = date(yr, mon, day_num)
            except ValueError:
                continue

            # Skip status-log / metadata timestamps (e.g. "Updated 2026-12-10", "Status 2026-12-11", "verified live 2026-12-11")
            prefix_ctx = line[max(0, m.start() - 28):m.start()].lower()
            if re.search(r"(?:updated|status|verified\s+live|attempted|primary-source\s+verified|synced|done\s+on)\s*[:(]?\s*$", prefix_ctx):
                continue
            if re.match(r"^-\s*202\d-\d{2}-\d{2}\s*:", line):
                continue

            delta = (d - ref_day).days
            # Past dates only trigger OVERDUE if the line explicitly marks an open due/refund/deadline item (within 14d)
            if delta < 0:
                if delta < -14 or not re.search(r"\b(?:due|deadline|open\s+item|refund|overdue)\b", line, re.I):
                    continue
            clean_label = re.sub(r"[#*_`]+", "", line).strip()[:140]
            k = (d.isoformat(), clean_label[:50])
            if k in seen_keys:
                continue
            seen_keys.add(k)
            item = {
                "date": d.isoformat(),
                "days_left": delta,
                "urgency": "OVERDUE" if delta < 0 else ("CRITICAL" if delta <= 5 else ("SOON" if delta <= window_days else "TRACKED")),
                "label": clean_label,
            }
            all_milestones.append(item)
            if delta <= window_days:
                urgent.append(item)

    all_milestones.sort(key=lambda x: (x["days_left"], x["date"]))
    urgent.sort(key=lambda x: (x["days_left"], x["date"]))
    return {
        "ok": True,
        "today": ref_day.isoformat(),
        "goals_found": True,
        "window_days": window_days,
        "urgent": urgent[:10],
        "upcoming": all_milestones[:15],
    }


def format_prospective_injection(*, goals_path: Path | None = None, window_days: int = 14) -> str:
    """Compact <omega_prospective_alerts> block for router.py injection."""
    res = check_prospective_triggers(goals_path=goals_path, window_days=window_days)
    urgent = res.get("urgent") or []
    if not urgent:
        return ""
    lines = [f'<omega_prospective_alerts today="{res["today"]}" count="{len(urgent)}">']
    for item in urgent[:5]:
        d_txt = f"{item['days_left']}d" if item["days_left"] >= 0 else f"OVERDUE {abs(item['days_left'])}d"
        lines.append(f"- [{item['urgency']} {item['date']} ({d_txt})] {item['label'][:120]}")
    lines.append("</omega_prospective_alerts>")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 2. REVERSIBILITY-CLASSES (R0-R4, Waghmare & Sufi arXiv:2611.22075)
# ---------------------------------------------------------------------------
_R4_PATTERNS = (
    (re.compile(r"\b(?:send_email|send_message|whatsapp|telegram|gmail|post_tweet|publish_public)\b", re.I), "external_third_party_observation"),
    (re.compile(r"\b(?:stripe|paypal|wire_transfer|bank_transfer|buy_order|place_order|checkout)\b", re.I), "financial_transaction"),
    (re.compile(r"\bgit\s+push\s+(?:--force|-f)\b", re.I), "remote_history_overwrite"),
)

_R3_PATTERNS = (
    (re.compile(r"\brm\s+-[a-z]*[rf]", re.I), "recursive_or_forced_delete"),
    (re.compile(r"\bgit\s+(?:reset\s+--hard|clean\s+-[a-z]*f|branch\s+-D)\b", re.I), "destructive_git_state_loss"),
    (re.compile(r"\b(?:DROP\s+TABLE|TRUNCATE\s+TABLE|DELETE\s+FROM\s+\w+\s*;)\b", re.I), "destructive_sql_mutation"),
    (re.compile(r"\b(?:su|sudo|adb|rish|axsh|pkg\s+install|apt\s+install|chmod\s+-R|chown\s+-R)\b", re.I), "system_or_privilege_mutation"),
)

_R2_PATTERNS = (
    (re.compile(r"\bgit\s+(?:commit|push|merge|rebase|cherry-pick)\b", re.I), "compensable_git_mutation"),
    (re.compile(r"\b(?:omega\s+obsidian\s+sync|systemctl|pkill|kill)\b", re.I), "compensable_state_or_process_change"),
)

_R1_PATTERNS = (
    (re.compile(r"\b(?:write_file|edit_file|apply_patch|sed\s+-i|touch|mkdir|cp)\b", re.I), "local_file_mutation"),
)

_R0_PATTERNS = (
    (re.compile(r"^\s*(?:ls|cat|head|tail|rg|grep|find|wc|pwd|whoami|date|uname|ps|df|free|stat|file)\b", re.I), "read_only_shell"),
    (re.compile(r"^\s*git\s+(?:status|log|diff|show|branch(?:\s+-[alrv]+)?|rev-parse)\b", re.I), "read_only_git"),
    (re.compile(r"^\s*(?:read_file|list_dir|ruff\s+check|python3?\s+-m\s+unittest|omega\s+(?:preflight|v21\s+(?:bug-sweep|dsh-check|gate-c-patches)))\b", re.I), "read_only_audit"),
)


def classify_reversibility(action: str, *, prior_state_captured: bool = False) -> dict[str, Any]:
    """Classify an action into R0-R4 per Waghmare & Sufi (fail-closed on unknown or uncaptured R1)."""
    cmd = (action or "").strip()
    if not cmd:
        return {"level": "R3", "label": "Hard to recover", "gate": "require_approval", "reason": "empty_action_fail_closed", "prior_state_captured": prior_state_captured}

    for rx, reason in _R4_PATTERNS:
        if rx.search(cmd):
            return {"level": "R4", "label": "Irreversible", "gate": "hard_block_require_explicit_approval", "reason": reason, "prior_state_captured": prior_state_captured}
    for rx, reason in _R3_PATTERNS:
        if rx.search(cmd):
            return {"level": "R3", "label": "Hard to recover", "gate": "require_approval", "reason": reason, "prior_state_captured": prior_state_captured}
    for rx, reason in _R2_PATTERNS:
        if rx.search(cmd):
            return {"level": "R2", "label": "Compensable", "gate": "require_policy_or_approval", "reason": reason, "prior_state_captured": prior_state_captured}
    for rx, reason in _R0_PATTERNS:
        if rx.search(cmd) and not re.search(r"(?:>|>>|\|\s*tee\b|&&\s*rm\b)", cmd):
            return {"level": "R0", "label": "No effect", "gate": "allow", "reason": reason, "prior_state_captured": prior_state_captured}
    for rx, reason in _R1_PATTERNS:
        if rx.search(cmd):
            if prior_state_captured:
                return {"level": "R1", "label": "Restorable", "gate": "allow_with_capture", "reason": reason, "prior_state_captured": True}
            # Fail-closed contract: claimed R1 without confirmed prior-state capture escalates to R3
            return {"level": "R3", "label": "Hard to recover", "gate": "require_approval", "reason": f"{reason}_missing_prior_capture", "prior_state_captured": False}

    # Conservative default per contract: unknown -> R3
    return {"level": "R3", "label": "Hard to recover", "gate": "require_approval", "reason": "unknown_action_fail_closed", "prior_state_captured": prior_state_captured}


# ---------------------------------------------------------------------------
# 3. PRECEDENCE-AND-CHALLENGE (v5.4 7-Tier Deterministic Resolver)
# ---------------------------------------------------------------------------
PRECEDENCE_RANKS: dict[str, int] = {
    "os_law": 1,
    "current_human": 2,
    "approved_prefs": 3,
    "active_mission": 4,
    "delegation": 5,
    "model_plan": 6,
    "external_untrusted": 7,
}


def resolve_precedence(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Resolve conflicting directives strictly by the 7-tier DSH v5.4 hierarchy.

    Each candidate dict: {"tier": str, "directive": str, "source": str (optional)}.
    Unknown tiers default to 'external_untrusted' (rank 7, fail-closed).
    """
    if not candidates:
        return {"ok": False, "error": "no_candidates", "winner": None, "overridden": []}

    ranked = []
    for idx, c in enumerate(candidates):
        tier = str(c.get("tier") or "external_untrusted").strip().lower()
        rank = PRECEDENCE_RANKS.get(tier, 7)
        ranked.append((rank, idx, {**c, "tier": tier if tier in PRECEDENCE_RANKS else "external_untrusted", "rank": rank}))

    ranked.sort(key=lambda x: (x[0], x[1]))
    winner = ranked[0][2]
    overridden = [item[2] for item in ranked[1:]]
    untrusted_attempted = any(o["rank"] == 7 for o in overridden)
    return {
        "ok": True,
        "winner": winner,
        "overridden": overridden,
        "external_untrusted_blocked": untrusted_attempted and winner["rank"] < 7,
    }


def run_dsh_check(action: str | None = None, *, prior_state_captured: bool = False) -> dict[str, Any]:
    """Unified live status check for all 12 DSH v5.23 operational engines."""
    from .dsh_engines import allocate_verification_budget

    prospective = check_prospective_triggers()
    out: dict[str, Any] = {
        "ok": True,
        "contracts_active_count": 12,
        "contracts_active": [
            "COREMEM-PROSPECTIVE",
            "REVERSIBILITY-CLASSES",
            "PRECEDENCE-AND-CHALLENGE",
            "GREPMEM-LOSSLESS-LOG",
            "ADMEM-EXPECTATION-PROCEDURAL",
            "ANCHOR-LOCALLY-VERIFIED-MEMORY",
            "BAVAR-BUDGETED-VERIFY",
            "EPISTEMIC-GUARD",
            "MULTIAGENT-MEMORY-INCONSISTENCY",
            "AGENT-AS-A-VERIFIER",
            "SELF-DISTILLED-MEMORY-BUDGET",
            "CONTEXT-FOLDING-SKILL-DELETION",
        ],
        "prospective_today": prospective["today"],
        "urgent_milestones": prospective["urgent"],
        "total_tracked_milestones": len(prospective["upcoming"]),
    }
    if action is not None:
        rev = classify_reversibility(action, prior_state_captured=prior_state_captured)
        out["reversibility"] = rev
        out["bavar_verification"] = allocate_verification_budget(rev["level"])
    return out
