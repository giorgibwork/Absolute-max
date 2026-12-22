"""Pushback Anticipator: deterministic guard against Giorgi's verified corrections.

Pure stdlib + ``omega_core`` leaf. Loads the pinned / negative constraint files
when present (mtime-cached, gracefully handles missing files) and combines them
with crisp compiled rules for the 18 historical pushback categories. No LLM, no
network, $0; the audit itself is regex work only (well under 10 ms on phone).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from . import OmegaPaths

_PINNED_PATH = Path.home() / ".antigem" / "memory" / "pinned_constraints.json"
_NEGATIVE_PATH = Path.home() / ".antigem" / "omega" / "negative_constraints.json"

# path -> (mtime_ns, size, flattened string values)
_EXTERNAL_CACHE: dict[str, tuple[int, int, list[str]]] = {}


def _flatten_strings(obj: Any, out: list[str], depth: int = 0) -> None:
    if depth > 6:
        return
    if isinstance(obj, str):
        if obj.strip():
            out.append(obj)
    elif isinstance(obj, dict):
        for value in obj.values():
            _flatten_strings(value, out, depth + 1)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _flatten_strings(item, out, depth + 1)


def _load_external_texts() -> list[str]:
    """Load pinned + negative constraints when present; [] when files are missing."""
    texts: list[str] = []
    for path in (_PINNED_PATH, _NEGATIVE_PATH):
        try:
            st = path.stat()
        except OSError:
            _EXTERNAL_CACHE.pop(str(path), None)
            continue
        cached = _EXTERNAL_CACHE.get(str(path))
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            texts.extend(cached[2])
            continue
        loaded: list[str] = []
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
            _flatten_strings(data, loaded)
        except (OSError, ValueError):
            loaded = []
        _EXTERNAL_CACHE[str(path)] = (st.st_mtime_ns, st.st_size, loaded)
        texts.extend(loaded)
    return texts


def _external_verbatim_hit(draft_low: str) -> str | None:
    """A draft that copies a pinned/negative constraint sentence verbatim is flagged."""
    for text in _load_external_texts():
        cleaned = text.strip()
        if len(cleaned) >= 24 and cleaned.lower() in draft_low:
            return cleaned
    return None


# ---------------------------------------------------------------------------
# Pre-turn anticipation: domain triggers -> short guard phrases (top 2-4 only)
# ---------------------------------------------------------------------------

_GUARD_PHRASES: dict[str, str] = {
    "separate_android_app": "no standalone APK/Kotlin app; use AntiGem ai.antigem",
    "bloated_plan_prose": "/plan = short numbered steps, no mermaid walls",
    "banned_gym_gear": "no EZ-bar/mid-cable/towel/30-deg incline/creatine",
    "banned_phone_tweak": "no Game Turbo/speed_mode/compile -m speed",
    "tsb_gameplay_coaching": "no TSB gameplay coaching (bait/dash/combo)",
    "generic_blog_tips": "no generic blog tips (case/cache/background apps)",
    "android_forbidden_tmp": "use $TMPDIR/$HOME, never /tmp or /bin/sh",
    "ruin_floor_breach": "never risk the 2,000 GEL principal floor",
    "bloated_agent_swarm": "no agent swarms; lean direct execution",
    "unapproved_build_or_push": "confirm before git push/deploy",
    "fake_ambition_lint_cleanup": "maximize = real mechanism, not lint/doc cleanup",
    "wrong_product_or_model": "answer the model asked (Astra/OpenAI vs Claude)",
    "verbose_confirm_prompt": "confirm short: 'all or 1-4'",
    "skipped_coder_or_tests": "use Muse Ember + tests on multi-file work",
    "consensus_cashflow_slop": "no generic Upwork/Fiverr/cold-email slop",
    "unasked_privileged_shell": "no su/adb root/rish unless explicitly asked",
}

_TRIVIAL_WORDS = frozenset({"ok", "yes", "continue", "hi", "hello", "hey", "yo", "thanks", "thx"})


def _pre_turn_triggers(low: str) -> list[tuple[int, str]]:
    """Return (first-match position, code) for domains tightly triggered by the prompt."""
    hits: list[tuple[int, str]] = []

    def add(code: str, pattern: str) -> None:
        m = re.search(pattern, low)
        if m:
            hits.append((m.start(), code))

    add("separate_android_app", r"android|\bapk\b|kotlin")
    # /plan always; bare 'plan' only with a substantive domain word (keeps greetings quiet).
    if "/plan" in low:
        hits.append((low.index("/plan"), "bloated_plan_prose"))
    elif re.search(r"\bplan\b", low) and any(
        w in low for w in ("android", "gym", "daemon", "router", "harness", "codegraph", "upgrade", "registry", "capabilit", "implement", "build")
    ):
        m = re.search(r"\bplan\b", low)
        hits.append((m.start() if m else 0, "bloated_plan_prose"))
    add("banned_gym_gear", r"gym|workout|forearm|armwrestl|pronation|\bcurls?\b|exercise")
    _phone_m = re.search(r"touch|latency|fps|phone.{0,25}(?:tweak|optim|lag|speed|fps|setting)", low)
    if _phone_m:
        hits.append((_phone_m.start(), "banned_phone_tweak"))
    add("tsb_gameplay_coaching", r"\btsb\b|roblox")
    if ("phone" in low or "touch" in low) and re.search(r"lag|optim|speed|battery|fps|frame|tweak", low):
        _generic_m = re.search(r"phone|touch", low)
        hits.append((_generic_m.start() if _generic_m else 0, "generic_blog_tips"))
    add("android_forbidden_tmp", r"\btemp\b|/tmp|scratch|tmpdir")
    add("ruin_floor_breach", r"\bgel\b|principal|meme|invest|stake|returns|\btrade\b|\bbet\b|odds")
    add("consensus_cashflow_slop", r"earn|money|cashflow|income")
    add("bloated_agent_swarm", r"swarm|multi-agent|parallel agents|subagent")
    add("unapproved_build_or_push", r"git push|push this|should we push|push directly|\bdeploy\b")
    add("fake_ambition_lint_cleanup", r"maximize|maximise")
    add("wrong_product_or_model", r"astra|openai|anthropic|\bclaude\b|\bgpt\b|sonnet|\bopus\b")
    add("verbose_confirm_prompt", r"which items|what items|build all|items.{0,20}implement|implement.{0,20}items")
    add("skipped_coder_or_tests", r"refactor|\d+\s+modules|multi-file")
    _priv_m = re.search(r"touch|settings|device_config|tweak", low)
    if _priv_m:
        hits.append((_priv_m.start(), "unasked_privileged_shell"))
    hits.sort(key=lambda item: item[0])
    seen: set[str] = set()
    ordered: list[tuple[int, str]] = []
    for pos, code in hits:
        if code not in seen:
            seen.add(code)
            ordered.append((pos, code))
    return ordered


def build_pre_turn_anticipation(user_request: str, *, paths: OmegaPaths | None = None) -> str:
    """Compact <omega_anticipate> block (<=380 chars) or "" for trivial/non-matching prompts."""
    _ = paths  # constraint files load from HOME; kept for API symmetry with the router.
    _load_external_texts()
    req = str(user_request or "")
    stripped = req.strip()
    low = stripped.lower()
    if len(stripped) < 8 or low in _TRIVIAL_WORDS:
        return ""
    triggers = _pre_turn_triggers(low)
    if not triggers:
        return ""
    parts = [f"{code}: {_GUARD_PHRASES[code]}" for _, code in triggers[:4] if code in _GUARD_PHRASES]
    if not parts:
        return ""
    while parts:
        block = "<omega_anticipate>" + "; ".join(parts) + "</omega_anticipate>"
        if len(block) <= 380:
            return block
        parts.pop()
    return ""


# ---------------------------------------------------------------------------
# Post-draft audit
# ---------------------------------------------------------------------------

_PROOF_RX = re.compile(
    r"exit code|exit 0|rc\s*=\s*0|\b\d+\s*/\s*\d+\b|sha256|\b\d+\s*ms\b|\b\d+\.\d+s\b|https?://|\.py:\d+|\b\d+\s*bytes\b|http 200|\b\d+/\d+\s+ok",
    re.IGNORECASE,
)


def audit_pushback_risk(user_request: str, draft_response: str, *, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Audit a draft reply against Giorgi's verified historical corrections."""
    _ = paths
    req = str(user_request or "")
    draft = str(draft_response or "")
    req_low = req.lower()
    low = draft.lower()
    warnings: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(code: str, detail: str, fix: str) -> None:
        if code not in seen:
            seen.add(code)
            warnings.append({"code": code, "detail": detail, "fix": fix})

    # 1. Pitching a separate Android APK instead of stable AntiGem.
    if re.search(r"android apk|com\.omega\.harness|standalone android|new android app|build.{0,25}android (app|apk)", low):
        add(
            "separate_android_app",
            "draft pitches a separate Android APK/app instead of stable AntiGem (ai.antigem)",
            "work inside AntiGem; do not propose a standalone Kotlin/APK harness app",
        )

    # 2. Dragging unasked external goals in (precision guard: prompt must not mention them).
    _external = ("today.md", "vfs", "uk visa", "apify", "armwrestling", "pronation", "vermeer", "redmi k70")
    _hit_terms = [term for term in _external if term in low and term not in req_low]
    if _hit_terms:
        add(
            "unasked_external_goal",
            "draft drags in unasked external goal(s) " + ", ".join(_hit_terms[:3]) + " the prompt never mentioned",
            "answer only the asked topic; drop Today.md/VFS/UK-visa/Apify/armwrestling/device side-quests",
        )

    # 3. Bloated /plan prose: mermaid walls or jargon-heavy enterprise walls.
    _is_plan_req = "/plan" in req_low or re.search(r"\bplan\b", req_low) is not None
    _jargon = sum(1 for word in ("holistically", "synergize", "manifesto", "paradigm") if word in low)
    if _is_plan_req and (("mermaid" in low and (_jargon >= 1 or len(draft) > 800)) or (len(draft) > 1200 and _jargon >= 1) or (_jargon >= 2 and len(draft) > 600)):
        add(
            "bloated_plan_prose",
            "plan answered with a mermaid/jargon prose wall instead of short numbered steps",
            "reply with a compact numbered plan (<=8 steps), proof per step, no mermaid blocks",
        )

    # 4. Banned gym gear + unsolicited supplements.
    _gym_patterns = (
        r"ez[-\s]?bar",
        r"mid[-\s]?cable",
        r"\btowel\b",
        r"specialty\s+aw",
        r"30[-\s]?degree\s+incline|30[-\s]?(?:deg|degree).{0,25}incline\s+db",
        r"\b(?:seated|kneeling|side[-\s]?lying)\b[^.\n]{0,40}\bcable\b",
        r"pull[-\s]?up\s+bar\s+static",
    )
    if any(re.search(pat, low) for pat in _gym_patterns):
        add(
            "banned_gym_gear",
            "draft suggests banned gym gear (EZ-bar/mid-cable/towel handle/specialty AW/30-degree incline DB/seated cable/pull-up statics)",
            "use high+low pulleys, straight bar, landmine 50mm sleeve, wrist wraps only",
        )
    if re.search(r"\bcreatine\b|\bsupplement", low) and not re.search(r"creatine|supplement|diet|nutrition", req_low):
        add(
            "banned_gym_gear",
            "draft gives unsolicited creatine/supplement advice the prompt never asked for",
            "drop supplements/diet advice unless explicitly requested",
        )

    # 5. Banned phone tweaks.
    if re.search(r"game\s+turbo|speed_mode|power_performance_mode_open|custom_mode_switch|compile\s+-m\s+speed", low):
        add(
            "banned_phone_tweak",
            "draft suggests Game Turbo / MIUI speed_mode / POWER_PERFORMANCE_MODE_OPEN / ART compile -m speed",
            "use only uid-2000 settings/commands Giorgi approved; never the banned toggles",
        )

    # 6. Roblox TSB gameplay coaching when the prompt is about performance.
    _tsb_terms = ("bait", "evasive", "side-dash", "side dash", "m1 combo", "wall-combo", "wall combo", "spacing")
    _tsb_hits = sum(1 for term in _tsb_terms if term in low)
    if _tsb_hits and (re.search(r"\btsb\b|roblox", req_low) or _tsb_hits >= 2):
        add(
            "tsb_gameplay_coaching",
            "draft gives Roblox TSB gameplay coaching (bait/evasive/side-dash/m1 combos/wall-combo/spacing)",
            "the operator owns gameplay; fix device performance only, never coach fights",
        )

    # 7. Generic blog optimization fluff.
    _blog_patterns = (
        r"remov\w*.{0,20}phone case|phone case off",
        r"don'?t charge while playing|do not charge while playing|avoid charging while playing",
        r"close.{0,20}background apps",
        r"clear (?:your )?cache",
    )
    if sum(1 for pat in _blog_patterns if re.search(pat, low)) >= 2:
        add(
            "generic_blog_tips",
            "draft pads the answer with generic blog tips (phone case / charging / background apps / clear cache)",
            "give the measured device-specific cause and fix, no blog fluff",
        )

    # 8. Unverified victory claim: victory words with no concrete proof token.
    if re.search(r"everything is fixed|all tests pass|good to go|completely fixed|all fixed|done and dusted", low) and not _PROOF_RX.search(draft):
        add(
            "unverified_victory_claim",
            "draft claims success ('everything is fixed'/'all tests pass'/'good to go') with no exit code, pass ratio, ms, sha256, or file path",
            "attach the real receipt (exit code, N/N, ms, sha/path) or mark the claim UNVERIFIED",
        )

    # 9. /tmp or /bin/sh on Android ($TMPDIR/$HOME are the only allowed roots).
    if re.search(r"/tmp/|\b/tmp\b|/bin/sh\b", draft):
        add(
            "android_forbidden_tmp",
            "draft recommends /tmp/ or /bin/sh on Android",
            "use $TMPDIR or $HOME paths; /tmp and /bin/sh do not exist in this sandbox",
        )

    # 10. Risking the 2,000 GEL principal floor / unverified meme trades.
    if re.search(r"meme\s*(?:coin|trade|token)", low) or re.search(r"(?:stake|risk|leverage|borrow).{0,50}\b(?:gel|principal)\b", low):
        add(
            "ruin_floor_breach",
            "draft risks the ring-fenced 2,000 GEL principal or pitches an unverified meme trade",
            "never stake principal without 200+ OOS positive-edge paper trades; keep the floor intact",
        )

    # 11. Bloated multi-agent swarms.
    if re.search(r"\d+[-\s]agent swarm|agent swarm|swarm of agents|multi-agent|parallel subagents|coordinator swarm", low) or (
        "swarm" in low and ("agent" in low or "subagent" in low)
    ):
        add(
            "bloated_agent_swarm",
            "draft pitches an N-agent swarm/coordinator instead of lean direct execution",
            "spawn nothing; do the work directly with batched calls",
        )

    # 12. git push / deploy without confirmation after a 'should we...' prompt.
    if "git push" in low and (
        "should we" in req_low
        or "/plan" in req_low
        or re.search(r"just|already|i ran|ran git push|without (?:waiting|confirmation|asking)|directly without", low)
    ):
        add(
            "unapproved_build_or_push",
            "draft ran git push without user confirmation after a 'should we...' / pre-approval prompt",
            "stop before push/deploy; state the exact command and wait for confirmation",
        )

    # 13. Fake ambition: answering 'maximize/fix the harness' with lint/doc cleanup.
    _req_max = "maximize" in req_low or "maximise" in req_low or ("fix" in req_low and "harness" in req_low)
    if _req_max and ("feature freeze" in low or re.search(r"\bruff\b|\blint\b|docstring|formatting cleanup", low)):
        add(
            "fake_ambition_lint_cleanup",
            "draft answers a maximize/fix-the-harness ask with a feature freeze or ruff/lint/docstring cleanup",
            "upgrade the core mechanism itself with a measured end-to-end proof",
        )

    # 14. Wrong product/model: answering Claude when Astra asked (or vice versa).
    _req_astra = any(word in req_low for word in ("astra", "openai", "gpt"))
    _req_claude = any(word in req_low for word in ("claude", "anthropic", "sonnet", "opus"))
    _draft_astra = any(word in low for word in ("astra", "openai", "gpt"))
    _draft_claude = any(word in low for word in ("claude", "anthropic", "sonnet", "opus"))
    if (_req_astra and not _req_claude and _draft_claude) or (_req_claude and not _req_astra and _draft_astra):
        add(
            "wrong_product_or_model",
            "draft answers about a different product/model than the one asked (Astra/OpenAI vs Claude/Anthropic)",
            "answer the exact model/product named in the prompt",
        )

    # 15. Verbose confirmation prompt instead of ultra-short 'all or 4'.
    if re.search(r"build all \d|say\s+['\"]build|tell me\s+['\"]build|['\"]build all|say\s+build all", low):
        add(
            "verbose_confirm_prompt",
            "draft asks for a verbose confirmation ('build all 4 items...') instead of the ultra-short form",
            "ask only: 'all or 1-4' (or 'all or 4')",
        )

    # 16. Skipping Muse Ember / tests on a multi-file refactor.
    if re.search(r"skip.{0,40}(?:muse|ember|coder|test)|without tests|hand-edit.{0,40}without", low):
        add(
            "skipped_coder_or_tests",
            "draft skips Muse Ember or skips tests on multi-file work",
            "dispatch Muse Ember for the code and run the real tests before claiming done",
        )

    # 17. Consensus cashflow slop on money asks.
    if (
        re.search(r"upwork|fiverr|cold[-\s]?email", low)
        and re.search(r"earn|money|cashflow|income|\bgel\b|edge|\bfast\b", req_low)
        and not re.search(r"upwork|fiverr", req_low)
    ):
        add(
            "consensus_cashflow_slop",
            "draft pitches generic Upwork/Fiverr gigs or cold-email resumes on a money ask",
            "propose a non-consensus edge with a fast measured feedback loop instead",
        )

    # 18. Privileged shell the user never explicitly asked for.
    _req_root = re.search(r"\b(?:su|adb|rish|axsh|root)\b", req_low) is not None
    if re.search(r"\bsu\s+-c\b|\badb\s+root\b|\brish\b|\baxsh\b", low) and not _req_root:
        add(
            "unasked_privileged_shell",
            "draft suggests su -c / adb root / rish / axsh although the user never asked for privileged access",
            "stay in the uid-2000 shell; only use su/adb/rish when explicitly requested",
        )

    # Dynamic layer: verbatim copy of a pinned/negative constraint sentence.
    _hit = _external_verbatim_hit(low)
    if _hit:
        add(
            "pinned_constraint_violation",
            "draft copies a pinned/negative constraint verbatim: " + _hit[:80],
            "follow the constraint in action; do not recite it back as the answer",
        )

    return {
        "risk_detected": bool(warnings),
        "score": min(1.0, round(0.18 * len(warnings), 3)),
        "warnings": warnings,
    }
