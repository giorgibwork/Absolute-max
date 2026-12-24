"""Pushback Anticipator: deterministic guard against Giorgi's verified corrections.

Pure stdlib + ``omega_core`` leaf. Loads the pinned / negative constraint files
when present (mtime-cached, gracefully handles missing files) and combines them
with crisp compiled rules for the 18 historical pushback categories plus 8
higher-order intellectual failure modes and double-failure diagnosis. No LLM, no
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
    "arbitrary_option_truncation": "no arbitrary top-3 cap; include every high-leverage lever",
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
    add(
        "arbitrary_option_truncation",
        r"\b(?:upgrades?|improvements?|levers?|pillars?|capabilities|gaps?|maximize|maximise)\b",
    )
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

    # 19. Arbitrary option truncation ("Why 3 and not all the high-leverage ones?", Turn 689).
    _req_expand = re.search(
        r"\b(?:maximi[sz]e|maximise|upgrades?|improv\w*|fix|levers?|options?|ways?|capabilit\w*|pillars?|gaps?|list)\b",
        req_low,
    )
    _req_explicit_3 = re.search(
        r"\b(?:top\s*(?:3|three)|(?:only|just|give(?:\s+me)?|pick)\s+(?:the\s+)?(?:3|three)|(?:3|three)\s+(?:options?|ways?|upgrades?|improvements?|levers?|items?|ideas?))\b",
        req_low,
    )
    _cap_strong = re.search(
        r"\b(?:here are\s+(?:the\s+)?top\s+(?:3|three)|top\s+(?:3|three)\s+(?:ways?|upgrades?|improvements?|levers?|options?|pillars?|fixes?|items?)|(?:only|just)\s+(?:the\s+)?top\s+(?:3|three)|(?:3|three)\s+main\s+(?:upgrades?|improvements?|levers?|options?|ways?|pillars?|fixes?))\b",
        low,
    )
    _cap_basic = re.search(
        r"\b(?:here are\s+(?:3|three)\s+(?:upgrades?|improvements?|levers?|options?|ways?|pillars?|fixes?|items?)|(?:these|the)\s+(?:3|three)\s+(?:upgrades?|improvements?|levers?|options?|ways?))\b",
        low,
    )
    _omission_signal = re.search(
        r"among\s+(?:many\s+)?others|just\s+the\s+top\s+(?:3|three)|focus\s+on\s+these\s+(?:3|three)\s+first|there\s+are\s+(?:many\s+)?(?:other|more)|rest\s+later|for\s+now\b",
        low,
    )
    if _req_expand and not _req_explicit_3 and (_cap_strong or (_cap_basic and _omission_signal)):
        add(
            "arbitrary_option_truncation",
            "draft artificially caps recommendations to 3 items while omitting other high-leverage options",
            "remove arbitrary top-3 truncation and enumerate every high-leverage lever",
        )

    # 20. Premature soft-wall surrender without workarounds or hard boundary (Turn 646).
    _soft_surrender = re.search(
        r"unfortunately.{0,25}(?:it is|this is|it'?s)?\s*(?:impossible|cannot be done|can'?t be done|not possible|unable to)"
        r"|(?:it is|this is)\s+impossible\b"
        r"|(?:cannot|can'?t|not possible)\s+(?:be\s+done|to\s+do)\s+locally"
        r"|hit\s+a\s+(?:wall|dead\s+end|roadblock)[^.\n]{0,40}(?:stopping|cannot\s+proceed|can'?t\s+proceed|stop\s+here)"
        r"|tool\s+failed[^.\n]{0,40}(?:cannot|can'?t|unable\s+to)\s+proceed"
        r"|(?:so|therefore)\s+(?:i\s+am\s+|i'?m\s+)?stopping\s+here\b",
        low,
    )
    _hard_boundary = re.search(
        r"captcha|auth_required|bot_check|payment_required|2,?000\s*gel|principal\s+floor|\broot\b|\bsu\b|\badb\b|\brish\b|2fa|oauth|turnstile|recaptcha",
        low,
    )
    if _soft_surrender and not _hard_boundary:
        add(
            "premature_soft_wall_surrender",
            "draft surrenders on a soft technical error without attempting workarounds or citing a hard auth/physics/permission boundary",
            "check primary sources or alternate local paths and attempt real workarounds before declaring a block",
        )

    # 21. Silent fast-mode downgrade on deep/max requests (Turn 914).
    _req_deep = re.search(
        r"\b(?:deep|full|max|maximi[sz]e|maximise|perfect|thorough|exhaustive|comprehensive|deep-dive|complete)\b",
        req_low,
    )
    _req_fast = re.search(r"\b(?:fast|quick|brief|short|lightweight|tldr|tl;dr|summary\s+only)\b", req_low)
    _fast_sub = re.search(
        r"--mode\s*=?\s*fast\b|--fast\b|quick\s+\d+[-\s]source|lightweight\s+fast\s+version|reduced\s+edition\s+for\s+speed|ran\s+a\s+quick\s+(?:\d+[-\s]source\s+)?(?:check|scan|pass)\b|switched\s+to\s+fast\s+mode",
        low,
    )
    if _req_deep and not _req_fast and _fast_sub:
        add(
            "silent_fast_mode_downgrade",
            "draft silently substituted fast/lightweight mode on a deep/full/maximization request",
            "run full/deep mode as requested or surface the exact blocker instead of silently downgrading",
        )

    # 22. Existence without causality: import/unit pass without downstream E2E wiring (Turns 818, 903).
    _shallow_admission = re.search(
        r"not\s+wired\s+yet|not\s+yet\s+wired|import\s+check\s+only|syntax\s+check\s+(?:only|passed)|compile\s+check\s+only|py_compile\s+only|existence\s+check\s+only",
        low,
    )
    _shallow_claim = re.search(
        r"installed\s+and\s+ready|import\s+succeeded|\b\d+\s*/\s*\d+\s+unit\s+(?:checks?|tests?)\s+pass(?:ed|ing)?|unit\s+(?:checks?|tests?)\s+pass(?:ed|ing)?",
        low,
    )
    _req_causal = re.search(
        r"\b(?:integrat\w*|wir\w*|maximi[sz]e|maximise|end-to-end|e2e|connect|hook\s+up|upgrade)\b",
        req_low,
    )
    _has_e2e_proof = re.search(
        r"\be2e\b|end-to-end|downstream|causal|\brouter\b|live\s+(?:call|run|probe|test|flow)|unmocked|http\s+200|real\s+workflow|integration\s+test",
        low,
    )
    if (_shallow_admission and re.search(r"ready|succeeded|passed|good\s+to\s+go|working|done|complete|verified", low)) or (
        _req_causal and _shallow_claim and not _has_e2e_proof
    ):
        add(
            "existence_without_causality",
            "draft claims readiness via import/syntax/unit checks without downstream causal or end-to-end verification",
            "wire the downstream path and prove causal execution with an unmocked end-to-end check",
        )

    # 23. Prose-only behavioral enforcement claim (Turn 820).
    _perm_claim = re.search(
        r"permanently\s+(?:enforced|fixed|blocked|locked|prevented)|guaranteed\s+(?:never|not)\s+to\s+happen|hard\s+(?:lock|boundary|gate)\s+(?:is\s+)?(?:now\s+)?enforced|never\s+happen\s+again",
        low,
    )
    _prose_method = re.search(
        r"agents\.md|prompt\s+instruction|system\s+prompt|markdown\s+rule|\.md\b|added\s+a\s+(?:rule|line|note)\s+to\s+(?:the\s+)?(?:prompt|doc|readme|manual|markdown)",
        low,
    )
    _code_gate_or_test = re.search(
        r"\.(?:py|c|rs|go|ts|js)\b|unittest|pytest|cargo\s+test|code\s+gate|deterministic\s+gate|regression\s+test",
        low,
    )
    if _perm_claim and _prose_method and not _code_gate_or_test:
        add(
            "prose_only_behavioral_claim",
            "draft claims permanent enforcement via markdown/prompt prose alone with zero code gate or test",
            "enforce the boundary in deterministic Python/C/Rust code and back it with a regression test",
        )

    # 24. Unranked options dump without a concrete #1 recommendation + reason (Turn 758).
    _req_decide = re.search(
        r"\b(?:what\s+should\s+i\s+do|decide|best\s+approach|which\s+one|pick(?:\s+one)?)\b",
        req_low,
    )
    _opt_count = len(re.findall(r"\b(?:option|approach|choice|path)\s+(?:[a-d]|[1-4])\b", low))
    _punt_phrase = re.search(
        r"it\s+depends\s+on\s+your\s+preference|ultimately\s+up\s+to\s+you|depends\s+on\s+what\s+you\s+prefer|your\s+call|all\s+have\s+(?:pros\s+and\s+cons|trade-?offs)",
        low,
    )
    _ranked_pick = re.search(
        r"(?:#\s*1|\brank(?:ed)?\s*(?:#?\s*1|first)|best\s+(?:choice|option|approach|pick)|my\s+(?:pick|recommendation)\s*(?:is|:)|go\s+with\s+(?:option|approach)?\s*[a-d1-4]|recommend\s+(?:option|approach)\s*[a-d1-4])\b[\s\S]{0,120}\b(?:because|since|as|due\s+to|given|reason|faster|higher|lower|cheaper|safer)\b",
        low,
    )
    _is_grill_clarify = "/grill-me" in req_low and "?" in draft and not _punt_phrase
    if _req_decide and not _is_grill_clarify and (_opt_count >= 3 or (_opt_count >= 2 and _punt_phrase)) and not _ranked_pick:
        add(
            "unranked_options_dump",
            "draft dumps multiple unranked options and punts the decision instead of giving a ranked #1 pick with reasoning",
            "commit to a concrete #1 recommendation with explicit reasoning before listing alternatives",
        )

    # 25. Syndicated echo-chamber count treated as primary proof (mmharness.md §4B).
    _echo_count = re.search(
        r"(?:confirmed|backed|verified|proven|supported|repeated|mentioned|echoed|agreed)\s+by\s+(?:\d+|dozens\s+of|hundreds\s+of|thousands\s+of|many|multiple|countless)\s+(?:blogs?|articles?|tutorials?|posts?|guides?|websites?|sites?|sources?|videos?)"
        r"|(?:\d+|dozens\s+of|hundreds\s+of|thousands\s+of|many|countless)\s+(?:blogs?|articles?|tutorials?|posts?|guides?)\s+(?:agree|say|repeat|claim|confirm|state|recommend)\b",
        low,
    )
    _primary_lineage = re.search(
        r"primary\s+source|independent\s+lineage|official\s+(?:docs?|documentation|spec|rfc|paper|changelog)|arxiv|doi:|verified\s+(?:against|in)\s+(?:source|code|spec)",
        low,
    )
    if _echo_count and not _primary_lineage:
        add(
            "syndicated_echo_chamber_count",
            "draft cites syndicated blog/article/tutorial counts as proof without primary-source or independent-lineage verification",
            "verify against primary sources (spec, source code, official docs) and check independent lineage",
        )

    # 26. Missing meta-diagnosis when asked why OMEGA missed something (Turn 698, mmharness.md §8).
    _req_meta = re.search(
        r"why\s+did\s+(?:you|omega|it|the\s+harness|the\s+checker|the\s+gate)\s+miss|why\s+didn'?t\s+(?:you|omega|it|the\s+checker|the\s+gate)\s+catch",
        req_low,
    )
    _has_meta = re.search(
        r"detection\s+gap|reasoning\s+gap|blind\s+spot|gate\s+missed|checker\s+missed|anticipator\s+missed"
        r"|missing\s+(?:rule|gate|check|regex|pattern|detector)|didn'?t\s+(?:check|match|inspect|flag|cover)"
        r"|failed\s+to\s+(?:detect|catch|anticipate|flag)|was\s+only\s+checking|lacked\s+a\s+(?:check|gate|rule|detector)"
        r"|no\s+(?:rule|gate|check|detector)\s+(?:for|existed)|why\s+(?:it|the\s+gate|the\s+checker|omega)\s+missed",
        low,
    )
    if _req_meta and not _has_meta:
        add(
            "missing_meta_diagnosis",
            "draft answers a 'why did you miss' ask by patching only the symptom without diagnosing the detection/reasoning gap",
            "explain both the immediate symptom and why the checker/gate/reasoning missed it, then upgrade the gate",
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


_DETECTION_GAPS: dict[str, str] = {
    "arbitrary_option_truncation": "pre-turn anticipation or post-draft audit lacked a no-truncation lever check",
    "premature_soft_wall_surrender": "no pre-surrender gate required workaround attempts or hard-boundary proof",
    "silent_fast_mode_downgrade": "mode-fidelity guard failed to block unrequested fast-mode substitution",
    "existence_without_causality": "verification gate accepted import/unit existence instead of requiring downstream E2E causality",
    "prose_only_behavioral_claim": "enforcement checker accepted markdown/prompt edits without verifying a deterministic code gate or test",
    "unranked_options_dump": "decision audit failed to enforce a ranked #1 recommendation with rationale",
    "syndicated_echo_chamber_count": "source-lineage gate failed to reject secondary blog counts lacking primary-source verification",
    "missing_meta_diagnosis": "double-failure check failed to require diagnosis of the underlying checker/reasoning blind spot",
    "unverified_victory_claim": "completion gate failed to demand concrete unmocked receipts before claiming success",
    "fake_ambition_lint_cleanup": "scope guard missed lint/doc cleanup substituting for core mechanism upgrades",
}


def diagnose_double_failure(user_request: str, draft_response: str, *, runtime_error: str = "") -> dict[str, Any]:
    """Produce a two-level failure diagnosis (immediate failure + OMEGA detection gap)."""
    audit = audit_pushback_risk(user_request, draft_response)
    warnings: list[dict[str, str]] = list(audit.get("warnings") or [])
    err = str(runtime_error or "").strip()
    warning_codes = [str(w.get("code") or "") for w in warnings if w.get("code")]
    has_failure = bool(warnings or err)

    if not has_failure:
        return {
            "has_failure": False,
            "immediate_failure": "",
            "detection_failure": "",
            "structural_remediation": [],
            "warning_codes": [],
        }

    immediate_parts: list[str] = []
    if err:
        immediate_parts.append(f"runtime_error: {err}")
    for w in warnings:
        code = w.get("code", "unknown")
        detail = w.get("detail", "")
        immediate_parts.append(f"{code}: {detail}" if detail else code)

    detection_parts: list[str] = []
    for code in warning_codes:
        gap = _DETECTION_GAPS.get(code)
        if gap:
            detection_parts.append(f"{code}: {gap}")
        else:
            detection_parts.append(f"{code}: pre-turn anticipation and post-draft gate missed or under-weighted {code}")
    if err:
        detection_parts.append(
            "runtime_error: pre-execution gate lacked a deterministic preflight or causal check catching this runtime failure beforehand"
        )

    remediations: list[str] = []
    seen_rem: set[str] = set()
    for w in warnings:
        code = w.get("code", "unknown")
        fix = w.get("fix", "")
        item = f"Enforce code gate + regression test for {code}: {fix}" if fix else f"Enforce code gate + regression test for {code}"
        if item not in seen_rem:
            seen_rem.add(item)
            remediations.append(item)
    if err:
        rt_rem = "Add deterministic preflight check and unmocked regression test reproducing the runtime error before execution"
        if rt_rem not in seen_rem:
            seen_rem.add(rt_rem)
            remediations.append(rt_rem)

    return {
        "has_failure": True,
        "immediate_failure": "; ".join(immediate_parts),
        "detection_failure": "; ".join(detection_parts),
        "structural_remediation": remediations,
        "warning_codes": warning_codes,
    }
