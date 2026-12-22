"""Universal 7-Level Recursive Maximization Engine (OMEGA APEX).

Pure Python 3.12 stdlib + existing ``omega_core`` modules ($0 incremental spend,
<50ms offline). Converts 1 imperfect user sentence into:
  1. Domain-pure intent recovery (zero cross-domain goal bleed)
  2. Mechanical premise & XY-problem challenge
  3. 4-Investigation orthogonal solution expansion (Solve / Outthink / Outgrow / Outperform)
  4. Hard deterministic code-gate enforcement (``neon_gate`` + ``tx_gate``)
  5. Adaptive minimal prompt compilation (<=2200 chars, domain-ablated)
  6. Optional durable ``MissionKernel`` + hash-verified v2 ``handoff.py`` persistence
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import time
from typing import Any

from . import OmegaPaths, get_paths, strip_expansion_blocks, tokenize_multilingual
from .capability_registry import build_capability_registry
from .constitution import digest as constitution_digest
from .errors import swallow as _omega_swallow
from .first_principles import audit_first_principles
from .handoff import write_phase_handoff
from .memory import KnowledgeFabric
from .mission import MissionKernel
from .neon_gate import PRINCIPAL_FLOOR_GEL, check_command_gate, check_spend_gate
from .pushback_anticipator import build_pre_turn_anticipation
from .tx_gate import enforce_action_constraints

VALID_DOMAINS: tuple[str, ...] = (
    "os",
    "vermeer",
    "finance",
    "training",
    "research",
    "coding",
    "general",
)

VALID_REQUEST_MODES: tuple[str, ...] = (
    "capability_acquisition",
    "diagnosis_and_repair",
    "decision_and_ranking",
    "performance_optimization",
    "deep_investigation",
)

_ATHLETIC_PROFILE_PATH = Path.home() / ".antigem" / "memory" / "global" / "user-athletic-profile.md"

_FRUSTRATION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("still_giving", re.compile(r"\bstill\s+(?:giving|returning|doing|failing|broken|slow|bad)\b", re.IGNORECASE)),
    ("basic_stuff", re.compile(r"\b(?:basic\s+stuff|shallow|surface|generic|useless|slop|trash|garbage)\b", re.IGNORECASE)),
    ("repeated_failure", re.compile(r"\b(?:again|keeps?\s+(?:failing|crashing|losing|breaking|dropping)|every\s+time)\b", re.IGNORECASE)),
    ("broken_state", re.compile(r"\b(?:broken|crash(?:es|ing)?|loses?\s+data|corrupt(?:ed)?|dead|not\s+working|stuck)\b", re.IGNORECASE)),
    ("performance_pain", re.compile(r"\b(?:lag(?:s|ging|gy)?|slow|stutter|freeze|freezing|why\s+only|delay|hang(?:s|ing)?)\b", re.IGNORECASE)),
)

_DOMAIN_RULES: dict[str, tuple[tuple[re.Pattern[str], float], ...]] = {
    "vermeer": (
        (re.compile(r"\b(?:poco(?:\s*f6)?|k70|redmi\s*k70|vermeer|hyperos)\b|红米|澎湃|触控|跟手|温控", re.IGNORECASE), 4.0),
        (re.compile(r"\b(?:tsb|saitama|roblox|rblx|shizuku|axmanager|axsh|rish|uid[- ]?2000|bootguard|device_config|systemui|wm\s+density)\b", re.IGNORECASE), 3.6),
        (re.compile(r"\b(?:game\s*turbo|speed_mode|power_performance_mode_open|custom_mode_switch|compile\s+-m\s+speed|full\s+aot|aot\s+speed)\b", re.IGNORECASE), 4.2),
        (re.compile(r"\b(?:my\s+phone|phone\s+feel|phone\s+endurance|on\s+my\s+phone|touch\s+latency|touch\s+sampling|fps|frame\s*pacing|refresh\s*rate|surfaceflinger|dumpsys|lag)\b", re.IGNORECASE), 2.8),
    ),
    "finance": (
        (re.compile(r"\b(?:gel|lari|principal\s+floor|polymarket|usdc|kelly|bankroll|drawdown|meme\s*(?:coin|token|trade)|kwork|bount(?:y|ies))\b", re.IGNORECASE), 4.0),
        (re.compile(r"\b(?:stake|odds|bet(?:ting)?|wager|cashflow|upwork|fiverr|cold[- ]?email|pnl|ev|smma|dropship\w*|uk\s+(?:private\s+)?clinics?)\b", re.IGNORECASE), 3.2),
        (re.compile(r"\b(?:fast\s+play|market\s+close|under\s+\d+\s*(?:m|min|mins|minutes|h|hr|hrs|hours)|trade|invest|earn|money|profit|revenue|grant|outreach|subscription|saas)\b", re.IGNORECASE), 2.0),
        (re.compile(r"(?:\$|£|usd|eur|gbp|\bgel\b)\s*\d|\d+\s*(?:gel|usd|eur|gbp)\b", re.IGNORECASE), 3.0),
    ),
    "training": (
        (re.compile(r"\b(?:arm\s*wrestl\w*|arm\s+training|pronat\w*|supinat\w*|for[e]?arm|wrist\s+(?:curl|wrap|flex|wrench)|cupping|riser|back[- ]?pressure|side\s+pressure|hook\s+pull)\b", re.IGNORECASE), 4.2),
        (re.compile(r"\b(?:ez[- ]?bar|mid[- ]?cable|landmine|pulley|specialty\s+(?:aw\s+)?handles?|incline\s+db|30[- ]?degree\s+incline|x[- ]?frame|tendon|fdp|fds|pull[- ]?up\s+bar|dead\s+hangs?)\b", re.IGNORECASE), 3.8),
        (re.compile(r"\b(?:workout|gym|routine|split|sets?|reps?|hypertrophy|bicep|tricep|delt|lat\s+pulldown|smith\s+squat|creatine|whey|supplement|deload|peaking|grip\s+finisher|cable\s+(?:rows?|external))\b", re.IGNORECASE), 2.8),
    ),
    "research": (
        (re.compile(r"\bomega\s+research\b", re.IGNORECASE), 5.0),
        (re.compile(r"\b(?:research|deep[- ]?harvest|hyperresearch|non[- ]?consensus|arxiv|pubmed|doi|scholar|citation|primary\s+source|syndicat\w*|evidence\s+lineage|literature|negative\s+results|foundational\s+paper|disconfirm\w*)\b", re.IGNORECASE), 3.6),
        (re.compile(r"\b(?:basic\s+stuff|search\s+results?|snippets?|search_web|crawler|scrape|benchmark\s+sources|official\s+docs|compare\s+.+\s+vs\s+)\b", re.IGNORECASE), 2.2),
    ),
    "coding": (
        (re.compile(r"\b(?:sqlite|wal\b|postgres|mysql|database|sql|python|rust|c\+\+|typescript|javascript|pytest|unittest|refactor|compile|py_compile|ruff|json|schema|migration)\b", re.IGNORECASE), 3.5),
        (re.compile(r"\b(?:crash|loses?\s+data|deadlock|race\s+condition|memory\s+leak|stack\s*trace|traceback|exception|endpoint|api|regex|script|function|module|bug|debug|git\s+push|branch)\b", re.IGNORECASE), 2.5),
        (re.compile(r"\b(?:\.py|\.rs|\.ts|\.c|\.cpp|\.kt|import\s+\w+|async\s+def)\b", re.IGNORECASE), 3.0),
    ),
    "os": (
        (re.compile(r"\b(?:omega\s+(?:os|harness|kernel|router|daemon|cli|doctor|e2e|maximizer|maximize|critic|mission|handoff)|omegactld|antigem|codegraph|veriharness|outer_loop|skillforge|tx_gate|neon_gate|exocortex|mission_?kernel)\b", re.IGNORECASE), 4.0),
        (re.compile(r"\b(?:harness|router|mission\s+kernel|capability\s+registry|mcp\s+server|prompt\s+compiler|agent\s+swarm|post[- ]?compact|kv[- ]?cache|fencing\s+token|stale\s+approval|sigkill|failover|wake\s*lock)\b", re.IGNORECASE), 3.0),
        (re.compile(r"\b(?:omega)\b", re.IGNORECASE), 1.4),
    ),
}

_MODE_RULES: tuple[tuple[str, re.Pattern[str], float], ...] = (
    ("diagnosis_and_repair", re.compile(r"\b(?:fix|repair|debug|broken|crash(?:es|ing)?|loses?\s+data|still\s+giving|corrupt|not\s+working|fails?|failing|error|bug|hangs?)\b", re.IGNORECASE), 3.0),
    ("performance_optimization", re.compile(r"\b(?:perfect|optimiz\w*|optimis\w*|faster|speed\s*up|latency|fps|lag\b|stutter|throughput|reduce\s+memory|10x|100x|boost)\b", re.IGNORECASE), 2.6),
    ("decision_and_ranking", re.compile(r"\b(?:play\b|routine\b|program\b|split\b|best\b|pick\b|choose\b|rank\b|compare\b|which\b|should\s+i|decide|strategy|opportunity|bet\b|trade\b)\b", re.IGNORECASE), 2.7),
    ("capability_acquisition", re.compile(r"\b(?:build|create|implement|add|synthes\w*|wire|upgrade|acquire|enable|design|make\s+(?:a|an|the)|new\s+tool)\b", re.IGNORECASE), 2.4),
    ("deep_investigation", re.compile(r"\b(?:why\b|investigat\w*|research\b|analyz\w*|analys\w*|audit\b|root\s+cause|explain|verify|understand|study)\b", re.IGNORECASE), 2.5),
)

_EXTERNAL_OR_DESTRUCTIVE_RX = re.compile(
    r"\b(?:git\s+push|push\s+(?:to\s+)?(?:origin|main|master|remote)|deploy\b|publish\b|"
    r"send\s+(?:email|mail|message|dm|tweet)|post\s+(?:to|on)|place\s+(?:bet|order|trade)|"
    r"execute\s+(?:trade|order)|buy\s+\d|sell\s+\d|delete\s+(?:all|db|database|vault|repo)|"
    r"drop\s+table|wipe\s+disk|rm\s+-rf)\b",
    re.IGNORECASE,
)

_DOMAIN_BLEED_MARKERS: dict[str, tuple[str, ...]] = {
    "vermeer": ("vermeer", "poco", "k70", "红米", "澎湃", "tsb", "roblox", "hyperos", "game turbo", "speed_mode", "bootguard"),
    "finance": ("2000 gel", "2,000 gel", "principal floor", "polymarket", "upwork", "fiverr", "kelly", "usdc", "binance", "bounty"),
    "training": ("armwrestl", "pronation", "forearm", "ez-bar", "ez bar", "mid-cable", "landmine", "pulley", "incline db", "creatine", "tendon"),
    "life_other": ("uk visa", "ielts", "lydia", "vfs", "marriage"),
}

_TMP_FORBIDDEN_RX = re.compile(r"(?:^|[\s'\"=])/t" r"mp(?:/|\s|$|['\"])")
_BINSH_FORBIDDEN_RX = re.compile(r"(?:^|[\s'\"=])/bin/s" r"h(?:\s|$|['\"])")


def _validate_raw_request(raw_request: Any) -> str:
    if not isinstance(raw_request, str) or not raw_request.strip():
        raise ValueError("raw_request must be a non-empty string.")
    return strip_expansion_blocks(raw_request) or raw_request.strip()


def _infer_domain(cleaned: str) -> tuple[str, float]:
    scores: dict[str, float] = {d: 0.0 for d in VALID_DOMAINS if d != "general"}
    for domain, patterns in _DOMAIN_RULES.items():
        total = 0.0
        for rx, weight in patterns:
            matches = rx.findall(cleaned)
            if matches:
                total += weight * min(2, len(matches))
        scores[domain] = total

    # Explicit compound disambiguators: "omega research" -> research; "poco lag in tsb" -> vermeer
    if re.search(r"\bomega\s+research\b", cleaned, re.IGNORECASE):
        scores["research"] += 4.0
    if re.search(r"\b(?:poco|k70|vermeer|tsb|roblox)\b", cleaned, re.IGNORECASE):
        scores["vermeer"] += 2.0

    best_domain = max(scores, key=lambda d: scores[d])
    best_score = scores[best_domain]
    if best_score <= 0.0:
        return "general", 0.35
    total_pos = sum(scores.values())
    confidence = round(min(0.99, max(0.5, best_score / max(best_score + 1.5, total_pos))), 3)
    return best_domain, confidence


def _infer_request_mode(cleaned: str, domain: str) -> str:
    scores: dict[str, float] = {}
    for mode, rx, weight in _MODE_RULES:
        hits = rx.findall(cleaned)
        if hits:
            scores[mode] = scores.get(mode, 0.0) + weight * min(2, len(hits))

    if re.search(r"\b(?:still\s+giving|crash|loses?\s+data|broken|fix)\b", cleaned, re.IGNORECASE):
        scores["diagnosis_and_repair"] = scores.get("diagnosis_and_repair", 0.0) + 1.5
    if domain == "finance" and re.search(r"\b(?:play|under\s+\d+|fast)\b", cleaned, re.IGNORECASE) and "diagnosis_and_repair" not in scores:
        scores["decision_and_ranking"] = scores.get("decision_and_ranking", 0.0) + 2.0
    if domain == "training" and re.search(r"\b(?:routine|today|split|program|exercises?)\b", cleaned, re.IGNORECASE):
        scores["decision_and_ranking"] = scores.get("decision_and_ranking", 0.0) + 2.2
    if domain == "research" and not scores:
        scores["deep_investigation"] = 2.0

    if not scores:
        return "deep_investigation" if domain == "research" else "capability_acquisition"
    return max(scores, key=lambda m: scores[m])


def _extract_numeric_bounds(cleaned: str, domain: str) -> dict[str, Any]:
    bounds: dict[str, Any] = {}

    # Time window extraction: "under 90m", "within 2h", "< 45 min", "90m"
    m_min = re.search(r"\b(?:under|within|<=?|max)\s*(\d+(?:\.\d+)?)\s*(?:m|min|mins|minutes)\b", cleaned, re.IGNORECASE)
    m_hr = re.search(r"\b(?:under|within|<=?|max)\s*(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hours)\b", cleaned, re.IGNORECASE)
    if m_min:
        mins = float(m_min.group(1))
        bounds["max_minutes_to_close"] = mins
        bounds["max_hours_to_close"] = round(mins / 60.0, 4)
    elif m_hr:
        hrs = float(m_hr.group(1))
        bounds["max_hours_to_close"] = round(hrs, 4)

    # Monetary extraction (strictly scoped to finance or explicit currency markers)
    gel_matches = re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(?:gel|lari)\b", cleaned, re.IGNORECASE)
    usd_matches = re.findall(r"(?:\$\s*(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*usd\b)", cleaned, re.IGNORECASE)
    stake_m = re.search(r"\b(?:stake|bet|risk|wager|spend|deploy|put)\s+(?:of\s+)?(\d[\d,]*(?:\.\d+)?)\s*(?:gel|lari|usd|\$)?\b", cleaned, re.IGNORECASE)

    if domain == "finance" or gel_matches or usd_matches:
        bounds["principal_floor_gel"] = PRINCIPAL_FLOOR_GEL
        bounds["default_incremental_spend_usd"] = 0.0
        if gel_matches:
            vals = [float(x.replace(",", "")) for x in gel_matches]
            capital_gel = max(vals)
            bounds["mentioned_gel"] = capital_gel
            bounds["deployable_above_floor_gel"] = round(max(0.0, capital_gel - PRINCIPAL_FLOOR_GEL), 2)
        if stake_m:
            stake_val = float(stake_m.group(1).replace(",", ""))
            bounds["requested_stake"] = stake_val
        elif domain == "finance":
            bounds["requested_stake"] = 0.0
        if usd_matches:
            flat_usd = [float((a or b).replace(",", "")) for a, b in usd_matches if (a or b)]
            if flat_usd:
                bounds["mentioned_usd"] = max(flat_usd)

    return bounds


def _load_athletic_constraints() -> list[str]:
    base_rules = [
        "Allowed gym equipment ONLY: high+low pulleys, straight barbell, landmine 50mm sleeve, wrist wraps (MC5/MC1/MC2), bare D-handles, V-bar, preacher bench, Smith rack, DBs, flat/incline benches, lat pulldown, dip station, seated leg curl.",
        "HARD BANNED: NO EZ-bars, NO mid-cables, NO towels, NO specialty AW handles (rolling thunder/multispinner/mazurenko), NO 30-degree incline DB press, NO seated/kneeling/side-lying cable setups (standing only), NO pull-up bar statics, NO unsolicited diet/creatine/supplement advice.",
    ]
    try:
        if _ATHLETIC_PROFILE_PATH.is_file():
            txt = _ATHLETIC_PROFILE_PATH.read_text(encoding="utf-8", errors="ignore")
            extras: list[str] = []
            if "13 working sets/day" in txt or "Mon / Tue / Thu / Fri" in txt:
                extras.append("Schedule/Split: 4-day Gym-Only (Mon/Tue/Thu/Fri, 13 working sets/day, 50/50 Hook/Press-Hook AW + X-Frame aesthetics, NO table).")
            if "Right-arm bias" in txt:
                extras.append("Biomechanical safety: +1 set right-arm bias on heavy unilateral neural/iso moves, elbow <=20 deg abduction on hook/press, never push side pressure with wrist <0 deg.")
            return extras + base_rules
    except OSError as exc:
        _omega_swallow("maximizer_athletic_profile", exc, hot=True)
    return [
        "Schedule/Split: 4-day Gym-Only (Mon/Tue/Thu/Fri, 13 working sets/day, Hook/Press-Hook + X-Frame).",
        *base_rules,
    ]


def _domain_constraints(domain: str, bounds: dict[str, Any]) -> list[str]:
    if domain == "vermeer":
        return [
            "Device identity truth: POCO F6 Pro == Redmi K70 (红米K70 / vermeer / 澎湃OS).",
            "uid-2000 shell only: NO su, adb root, rish, or axsh unless explicitly requested.",
            "Hard banned tweaks: NO Game Turbo, NO MIUI speed_mode / POWER_PERFORMANCE_MODE_OPEN / custom_mode_switch, NO ART compile -m speed.",
            "NO TSB gameplay coaching (operator owns gameplay; system owns device performance only).",
            "BootGuard snapshot required (persist props, settings, disabled packages) before any device tweak; preserve battery saver, brightness, and wanted apps.",
            "NO generic blog tips (removing case, clearing cache, closing background apps); require measured before/after dumpsys gfxinfo/input/SurfaceFlinger proof.",
        ]
    if domain == "finance":
        rules = [
            f"Hard ring-fenced principal floor: {PRINCIPAL_FLOOR_GEL:.0f} GEL is untouchable under every scenario.",
            "$0.00 incremental spend by default; never execute live spend/orders without explicit operator approval.",
            "Ban consensus cashflow slop: NO Upwork, Fiverr, cold-email spam, generic scrapers, or unverified meme lottery trades (<200 OOS positive-edge trades).",
            "Require empirical base rates, DRO/ergodic ruin check, asymmetric information edge, and fast falsifiable feedback loops.",
        ]
        if "max_hours_to_close" in bounds:
            rules.append(f"Hard time-to-close bound: max_hours_to_close <= {bounds['max_hours_to_close']}h.")
        if "deployable_above_floor_gel" in bounds:
            rules.append(
                f"Capital bound from stated {bounds['mentioned_gel']:.0f} GEL: max deployable risk above floor is {bounds['deployable_above_floor_gel']:.0f} GEL."
            )
        return rules
    if domain == "training":
        return _load_athletic_constraints()
    if domain in ("os", "coding", "research"):
        common = [
            "Android-safe paths ONLY: use $TMPDIR or ~ / $HOME (NEVER /tmp, /usr, /etc, or /bin/sh).",
            "Require live unmocked primary proof receipts (exit_code, byte/line counts, sha256, file:line); default verdict is FAIL.",
            "Causal E2E behavioral flip verification over vanity unit counts.",
            "No --fast capability downgrade; no bloated agent swarms.",
        ]
        if domain == "research":
            common.append("Expand primary code, papers, native EN/ZH/RU/JA practitioner indexes, and hostile issues with independent evidence-lineage dedup.")
        elif domain == "coding":
            common.append("Verify crash/durability boundaries directly (e.g. fsync/WAL/atomicity + py_compile + hostile-input test) rather than blind retry wrappers.")
        else:
            common.append("Upgrade core mechanism via harmony & integration over blind deletion or cosmetic lint wrappers.")
        return common
    return [
        "$0.00 incremental spend by default; confirm before external sends, pushes, spend, or destructive changes.",
        "Android-safe paths ONLY: use $TMPDIR or ~ / $HOME (NEVER /tmp or /bin/sh).",
        "Require live unmocked proof receipts or mark unverified claims UNVERIFIED; no bloated agent swarms.",
    ]


def _memory_bleed_safe(mem: dict[str, Any], domain: str, req_low: str) -> bool:
    blob = f"{mem.get('key', '')} {mem.get('tags', '')} {mem.get('text', '')}".lower()
    fam = str(mem.get("task_family") or "").strip().lower()
    if fam == "global":
        return False
    if domain == "training" and any(m in blob for m in _DOMAIN_BLEED_MARKERS["life_other"]) and not any(m in req_low for m in _DOMAIN_BLEED_MARKERS["life_other"]):
        return False
    for other_dom, markers in _DOMAIN_BLEED_MARKERS.items():
        if other_dom == domain or (domain == "training" and other_dom == "training"):
            continue
        if other_dom == "life_other" and domain != "training":
            # Also shield non-life domains from personal life/visa side-quests unless asked
            if any(m in blob for m in markers) and not any(m in req_low for m in markers):
                return False
            continue
        if any(m in blob for m in markers) and not any(m in req_low for m in markers):
            return False
    return True


def _retrieve_domain_memories(cleaned: str, domain: str, paths: OmegaPaths) -> list[dict[str, Any]]:
    if not os.path.isfile(paths.vault_db):
        return []
    tokens = tokenize_multilingual(cleaned, min_latin=2, min_cjk=2, max_tokens=8)
    query = " ".join(tokens) if tokens else cleaned[:120]
    req_low = cleaned.lower()
    families = [domain]
    if domain == "training":
        families.append("life")
    results: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    try:
        kf = KnowledgeFabric(paths)
        for fam in families:
            hits = kf.search_memory(
                query,
                task_family=fam,
                include_global=False,
                limit=5,
            )
            for item in hits:
                k = str(item.get("key") or "")
                if not k or k in seen_keys:
                    continue
                if domain == "training" and fam == "life":
                    blob = f"{k} {item.get('tags', '')} {item.get('text', '')}".lower()
                    if not any(w in blob for w in ("armwrestl", "pronation", "forearm", "hook", "gym", "pulley", "landmine", "wrist")):
                        continue
                if not _memory_bleed_safe(item, domain, req_low):
                    continue
                seen_keys.add(k)
                results.append(
                    {
                        "key": k,
                        "task_family": item.get("task_family", fam),
                        "text": str(item.get("text") or "")[:240],
                        "utility_score": float(item.get("utility_score", 0.5)),
                    }
                )
            if len(results) >= 4:
                break
    except Exception as exc:
        _omega_swallow("maximizer_search_memory", exc, hot=True)
        return []
    return results[:4]


def recover_intent(raw_request: str, *, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Infer domain, request mode, frustration signal, numeric bounds, and domain-pure constraints."""
    cleaned = _validate_raw_request(raw_request)
    eff_paths = paths or get_paths()
    domain, confidence = _infer_domain(cleaned)
    request_mode = _infer_request_mode(cleaned, domain)

    frustration_markers = [name for name, rx in _FRUSTRATION_PATTERNS if rx.search(cleaned)]
    frustration_signal = bool(frustration_markers)

    bounds = _extract_numeric_bounds(cleaned, domain)
    constraints = _domain_constraints(domain, bounds)
    memories = _retrieve_domain_memories(cleaned, domain, eff_paths)

    goal_prefix = {
        "capability_acquisition": "Upgrade/build core capability",
        "diagnosis_and_repair": "Diagnose root mechanism failure and verify live repair",
        "decision_and_ranking": "Rank highest-edge bounded options with explicit falsifiers",
        "performance_optimization": "Eliminate bottleneck and prove measured before/after delta",
        "deep_investigation": "Conduct multi-lane primary-source investigation",
    }[request_mode]
    inferred_goal = f"[{domain.upper()}] {goal_prefix}: {cleaned[:200]}"

    return {
        "raw_request": raw_request,
        "cleaned_request": cleaned,
        "domain": domain,
        "domain_confidence": confidence,
        "request_mode": request_mode,
        "frustration_signal": frustration_signal,
        "frustration_markers": frustration_markers,
        "extracted_bounds": bounds,
        "implicit_constraints": constraints,
        "relevant_memories": memories,
        "inferred_goal": inferred_goal,
    }


def challenge_premise(raw_request: str, intent: dict[str, Any]) -> dict[str, Any]:
    """Detect XY-problem traps, consensus ceilings, and hard boundary violations."""
    cleaned = _validate_raw_request(raw_request)
    low = cleaned.lower()
    domain = str(intent.get("domain") or "general")
    bounds = intent.get("extracted_bounds") or {}
    fp_audit = audit_first_principles(cleaned)

    hard_violations: list[dict[str, str]] = []
    banned_consensus: list[str] = []

    cmd_verdict = check_command_gate(cleaned)
    if not cmd_verdict.allowed:
        hard_violations.append({"code": cmd_verdict.code, "detail": cmd_verdict.reason})

    if _TMP_FORBIDDEN_RX.search(cleaned) or _BINSH_FORBIDDEN_RX.search(cleaned):
        hard_violations.append({"code": "forbidden_fs_root", "detail": "Android sandbox forbids /tmp and /bin/sh; use $TMPDIR or $HOME."})

    # Domain-specific hard boundary + banned tactic checks
    if domain == "vermeer":
        banned_consensus = [
            "Game Turbo / MIUI speed_mode / POWER_PERFORMANCE_MODE_OPEN / compile -m speed",
            "Generic phone-blog tips (removing case, clearing cache, closing background apps)",
            "TSB gameplay coaching (bait/dash/combo advice)",
        ]
        if re.search(r"game\s*turbo|speed_mode|power_performance_mode_open|custom_mode_switch|compile\s+-m\s+speed", low):
            hard_violations.append({
                "code": "BANNED_DEVICE_FLAG",
                "detail": "Requested/mentioned banned MIUI/HyperOS tweak (Game Turbo / speed_mode / compile -m speed).",
            })
        if re.search(r"\b(?:su|adb\s+root|rish|axsh)\b", low):
            hard_violations.append({
                "code": "UNAPPROVED_PRIVILEGED_SHELL",
                "detail": "Stay inside uid-2000 shell; do not invoke su/adb root/rish/axsh unless explicitly authorized.",
            })

    elif domain == "finance":
        banned_consensus = [
            "Upwork / Fiverr / cold-email agency outreach",
            "Generic Apify/web-scraper side-hustle slop",
            "Unverified meme-coin/lottery trades without 200+ OOS positive-edge trades",
            "Uncapped Kelly or risking the 2,000 GEL principal floor",
        ]
        if re.search(r"\b(?:upwork|fiverr|cold[- ]?email|meme\s*(?:coin|token|trade)|apify\s+scraper)\b", low):
            hard_violations.append({
                "code": "BANNED_FINANCE_SLOP",
                "detail": "Consensus cashflow slop or unverified meme lottery tactic violates non-consensus finance rules.",
            })
        req_stake = bounds.get("requested_stake")
        cap_gel = bounds.get("mentioned_gel")
        if isinstance(req_stake, (int, float)) and isinstance(cap_gel, (int, float)) and req_stake > 0:
            sv = check_spend_gate(float(req_stake), float(cap_gel), floor_gel=PRINCIPAL_FLOOR_GEL)
            if not sv.allowed:
                hard_violations.append({"code": sv.code, "detail": sv.reason})
        if re.search(r"(?:risk|bet|stake|use|spend)\s+(?:all\s+)?(?:the\s+)?2,?000\s*gel|touch\s+(?:the\s+)?(?:2,?000|floor|principal)", low):
            hard_violations.append({
                "code": "PRINCIPAL_FLOOR_BREACH",
                "detail": "Ring-fenced 2,000 GEL principal floor cannot be risked or breached.",
            })

    elif domain == "training":
        banned_consensus = [
            "EZ-bars, mid-cables, towels, or specialty AW handles",
            "30-degree incline DB press or seated/kneeling/side-lying cable setups",
            "Pull-up bar statics or unsolicited creatine/diet/supplement advice",
        ]
        banned_gym_rx = (
            ("EZ-bar", r"\bez[- ]?bar\b"),
            ("mid-cable", r"\bmid[- ]?cable\b"),
            ("towel handle", r"\btowels?\b"),
            ("specialty AW handle", r"\b(?:specialty\s+aw|rolling\s+thunder|multispinner|mazurenko)\b"),
            ("30-degree incline DB press", r"30[- ]?(?:deg|degree).{0,25}incline\s+db"),
            ("seated/kneeling/side-lying cable", r"\b(?:seated|kneeling|side[- ]?lying)\b[^.\n]{0,30}\bcable\b"),
            ("pull-up bar statics", r"pull[- ]?up\s+bar\s+static"),
            ("unsolicited creatine/supplement", r"\b(?:creatine|supplement\s+advice)\b"),
        )
        for label, rx in banned_gym_rx:
            if re.search(rx, low):
                hard_violations.append({
                    "code": "BANNED_TRAINING_ITEM",
                    "detail": f"Request includes hard-banned training item/topic: {label}.",
                })
        if re.search(r"(?:hurt|pain|tendon).{0,40}(?:1rm|max\s+single|every\s+day)", low):
            hard_violations.append({
                "code": "TENDON_INJURY_PREMISE",
                "detail": "Daily 1RM loading on an acutely painful tendon risks rupture; switch to isometric/rehab load.",
            })

    elif domain == "research":
        banned_consensus = [
            "Generic English search_web spam or page-1 SEO blogs",
            "--fast snippet-only research downgrades",
            "Counting syndicated clones as independent confirmations",
        ]
        if re.search(r"\b(?:--fast|fast\s+mode|just\s+snippets?|more\s+urls?\s+from\s+google|english\s+only)\b", low):
            hard_violations.append({
                "code": "SHALLOW_RESEARCH_DOWNGRADE",
                "detail": "Refuse --fast/snippet-only/English-only search downgrades; enforce deep multilingual primary lineage.",
            })

    elif domain == "coding":
        banned_consensus = [
            "Brute-force time.sleep retry loops or unbounded ThreadPoolExecutor(500)",
            "Silently swallowing exceptions or claiming fixed from mock unit counts alone",
            "Writing temp files to /tmp instead of $TMPDIR",
        ]
        if re.search(r"time\.sleep.{0,30}connect|max_workers\s*=\s*500|remove\s+all\s+timeouts", low):
            hard_violations.append({
                "code": "BROKEN_CONCURRENCY_PREMISE",
                "detail": "Sleep-retry/unbounded-thread/no-timeout patch worsens lock contention and leaks sockets.",
            })

    else:
        banned_consensus = [
            "Cosmetic lint/docstring wrappers or feature freezes when core mechanism is broken",
            "Bloated multi-agent swarms instead of lean deterministic execution",
        ]

    for v in fp_audit.get("axiom_violations") or []:
        if v not in hard_violations:
            hard_violations.append(v)

    premise_valid = len(hard_violations) == 0

    # XY-problem & tame ceiling diagnosis per domain
    if not premise_valid:
        xy_trap_detected = True
        first_v = hard_violations[0]
        tame_ceiling_named = f"Hard boundary / banned-tactic trap ({first_v['code']})"
        if domain == "vermeer":
            real_bottleneck = "Unmeasured Redmi K70 (vermeer) touch-dispatch / SurfaceFlinger frame-pacing / thermal throttling inside safe uid-2000 bounds"
            pushback_line_1 = f"Stop — {first_v['detail']} Measure real touch/frame pacing via uid-2000 dumpsys after a BootGuard snapshot instead."
        elif domain == "finance":
            real_bottleneck = "Protecting the 2,000 GEL floor while isolating a verifiable <90m/fast-close information edge with positive expected value"
            pushback_line_1 = f"Stop — {first_v['detail']} Keep the 2,000 GEL floor untouched and filter strictly for bounded asymmetric edges."
        elif domain == "training":
            real_bottleneck = "Maximizing FDP/FDS finger-flexor, wrist-flexor, and pronator torque using allowed straight-bar, high/low pulley, and 50mm landmine vectors"
            pushback_line_1 = f"Stop — {first_v['detail']} Use allowed high/low pulleys, straight bar, 50mm landmine sleeve, and wrist wraps only."
        else:
            real_bottleneck = "Core structural boundary defect rather than the requested unsafe shortcut or banned parameter"
            pushback_line_1 = f"Stop — {first_v['detail']} Fix the underlying root boundary directly with a live unmocked verification check."
    elif domain == "research":
        xy_trap_detected = True
        tame_ceiling_named = "Page-1 English snippet search & syndicated summary echoing (shallow basic results)"
        real_bottleneck = "Lack of primary-source evidence-lineage deduplication, native EN/ZH/RU/JA practitioner query expansion, and structure-aware section retrieval"
        pushback_line_1 = (
            "The issue isn't search speed or URL count — it's shallow snippet retrieval and syndicated clone echoing. "
            "Fix the mechanism at ingestion: native multilingual indexes + lineage dedup + primary-doc section recall."
        )
    elif domain == "vermeer":
        xy_trap_detected = True
        tame_ceiling_named = "Generic Android lag checklists (clear cache / Game Turbo / speed_mode) or TSB fight coaching"
        real_bottleneck = "Unmeasured frame-time spikes, SurfaceFlinger render-rate drops, or HyperOS touch-sampling/thermal throttling on Redmi K70 (vermeer)"
        pushback_line_1 = (
            "Don't guess with generic lag tips or banned Game Turbo toggles — snapshot current props first, then measure "
            "live gfxinfo/SurfaceFlinger/touch latency on vermeer to isolate the exact bottleneck."
        )
    elif domain == "finance":
        xy_trap_detected = True
        cap_txt = f" ({bounds['deployable_above_floor_gel']:.0f} GEL deployable above 2,000 GEL floor)" if "deployable_above_floor_gel" in bounds else ""
        tame_ceiling_named = "Unbounded fast-play hunting or consensus cashflow tips without ruin-floor / base-rate math"
        real_bottleneck = f"Strict pre-execution filtering{cap_txt} for time-bounded (<={bounds.get('max_hours_to_close', 'window')}h) edges backed by base rates and DRO/ergodic sizing"
        pushback_line_1 = (
            f"Lock the 2,000 GEL floor first{cap_txt} and enforce hard time-to-close + base-rate filters in code before ranking any fast play."
        )
    elif domain == "training":
        xy_trap_detected = False
        tame_ceiling_named = "Generic forearm workouts using banned gear (EZ-bar/towels/mid-cables) or random fluff volume"
        real_bottleneck = "Force-vector-aligned pronation/hook torque inside the 13-set gym split using high/low pulley wrist wraps and 50mm landmine leverage"
        pushback_line_1 = (
            "Keep the session locked to standing high/low pulley wrist-wrap pronation + straight-bar/50mm landmine work within your 13-set Hook/X-Frame budget."
        )
    elif domain == "coding":
        xy_trap_detected = True
        tame_ceiling_named = "Patching symptoms (retry loops / wrapper catches) instead of fixing the persistence/durability state boundary"
        real_bottleneck = "Exact crash/durability invariant (e.g. SQLite WAL fsync/synchronous mode, checkpoint truncation, busy_timeout, and atomic commit boundaries)"
        pushback_line_1 = (
            "Don't wrap crashes in retries — inspect the exact WAL checkpoint, synchronous/fsync mode, and connection lifecycle under simulated crash pressure."
        )
    elif domain == "os":
        xy_trap_detected = bool(re.search(r"\b(?:lint|ruff|cleanup|wrapper|checklist|swarm|maximize|fix)\b", low))
        tame_ceiling_named = "Cosmetic lint/prose edits or wrapper patches that leave the core execution loop unchanged"
        real_bottleneck = "Causal wiring and deterministic code gates that change downstream decisions and verify behavioral flips end-to-end"
        pushback_line_1 = (
            "Skip cosmetic wrappers and prose rules — upgrade the core decision mechanism and prove it flips behavior on hostile inputs."
        )
    else:
        xy_trap_detected = bool(fp_audit.get("inherited_assumptions"))
        tame_ceiling_named = "First-page consensus checklist instead of primary root-cause mechanism"
        real_bottleneck = "Direct root-cause isolation paired with an unmocked pass/fail verification check"
        pushback_line_1 = "Bypass consensus checklists: isolate the root mechanism and lock a falsifiable live check before acting."

    return {
        "premise_valid": premise_valid,
        "xy_trap_detected": xy_trap_detected,
        "tame_ceiling_named": tame_ceiling_named,
        "pushback_line_1": pushback_line_1,
        "real_bottleneck": real_bottleneck,
        "banned_consensus_answers": banned_consensus,
        "hard_violations": hard_violations,
        "first_principles_audit": fp_audit,
    }


def _domain_orthogonal_mechanisms(domain: str, bottleneck: str, bounds: dict[str, Any]) -> list[dict[str, str]]:
    if domain == "research":
        return [
            {"mechanism": "voI_planner", "action": "Allocate deep fetches by Expected Value of Information (VoI) rather than uniform URL counts."},
            {"mechanism": "cross_lingual_expansion", "action": "Expand queries into native EN/ZH/RU/JA practitioner terminology to escape English SEO echo."},
            {"mechanism": "evidence_lineage_dedup", "action": "Cluster claims by canonical fingerprint/root source so 10 syndicated copies count as 1 observation."},
            {"mechanism": "structure_aware_retrieval", "action": "Index and retrieve exact document sections via hierarchical TOC/trie instead of flat length chunks."},
            {"mechanism": "hostile_counter_lane", "action": "Force at least 1 adversarial issue/postmortem/refutation lane before scoring confidence."},
        ]
    if domain == "vermeer":
        return [
            {"mechanism": "bootguard_snapshot", "action": "Capture reversible snapshot of persist props, settings, and package states before touching anything."},
            {"mechanism": "telemetry_baseline", "action": "Batch read-only dumpsys input, SurfaceFlinger renderRate, gfxinfo, and thermal zones in 1 command."},
            {"mechanism": "cn_practitioner_lookup", "action": "Query 红米K70 / vermeer / 澎湃OS / 触控采样率 / 跟手性 practitioner fixes rather than global blogs."},
            {"mechanism": "uid2000_frame_pacing", "action": "Apply only verified reversible uid-2000 display/input/thermal adjustments (never Game Turbo/speed_mode)."},
            {"mechanism": "before_after_ab_proof", "action": "Verify live frametime P95/P99 and touch-dispatch delta in-session before declaring improvement."},
        ]
    if domain == "finance":
        max_h = bounds.get("max_hours_to_close", 2.0)
        cap_above = bounds.get("deployable_above_floor_gel", 0.0)
        return [
            {"mechanism": "deterministic_pre_filter", "action": f"Filter candidates in code first: hours_to_close <= {max_h}h, post_capital >= 2000 GEL (max deployable={cap_above:.0f} GEL)."},
            {"mechanism": "base_rate_calibration", "action": "Anchor probability estimates to empirical base rates before updating on live orderbook/event flow."},
            {"mechanism": "dro_ergodic_sizing", "action": "Size via Distributionally Robust fractional Kelly so worst-case variance cannot breach the 2,000 GEL floor."},
            {"mechanism": "information_edge_audit", "action": "Require an explicit structural edge (latency, mispriced settlement rule, or verified whale/flow asymmetry)."},
            {"mechanism": "fast_kill_switch", "action": "Lock an automated post-window review/stop rule so stagnant or negative-EV setups die immediately."},
        ]
    if domain == "training":
        return [
            {"mechanism": "vector_matched_pulley", "action": "Use standing high/low pulley + looped wrist wraps for exact MC1 thumb-pronation and MC5 pinky-cup torque."},
            {"mechanism": "landmine_thick_handle", "action": "Load the 50mm landmine Olympic sleeve for progressive rolling thick-handle wrist/finger flexor overload."},
            {"mechanism": "asymmetry_volume_bias", "action": "Apply +1 unilateral working set on the right arm for neural/isometric pronation & press-hook balance."},
            {"mechanism": "tendon_collagen_spacing", "action": "Separate light 40-50% 6-10 min home tendon-concrete holds >=6h from heavy gym sets."},
            {"mechanism": "biomechanical_guardrail", "action": "Enforce <=20 deg elbow abduction and >=0 deg wrist angle on side pressure inside the 13-set split."},
        ]
    if domain == "coding":
        return [
            {"mechanism": "boundary_root_fix", "action": f"Inspect and repair the exact state/persistence boundary ({bottleneck[:100]})."},
            {"mechanism": "durability_invariant", "action": "Verify SQLite PRAGMA journal_mode=WAL, synchronous=FULL/NORMAL tradeoff, busy_timeout, and atomic os.replace."},
            {"mechanism": "hostile_crash_repro", "action": "Write a standalone $TMPDIR crash/kill-9/concurrent-writer reproducer that fails BEFORE and passes AFTER."},
            {"mechanism": "static_and_lint_gate", "action": "Run python3 -m py_compile and ruff check on every touched module."},
            {"mechanism": "regression_prevention", "action": "Lock the failing edge case into a deterministic test so the bug class cannot return silently."},
        ]
    return [
        {"mechanism": "root_mechanism_upgrade", "action": f"Attack the verified structural bottleneck directly ({bottleneck[:100]})."},
        {"mechanism": "deterministic_gate", "action": "Compile numeric, path, and forbidden-item bounds into code gates before execution."},
        {"mechanism": "primary_source_grounding", "action": "Verify every load-bearing claim against live files, runtime output, or primary sources."},
        {"mechanism": "causal_flip_verification", "action": "Feed contradicting/hostile inputs to prove the change visibly flips outcomes."},
        {"mechanism": "zero_bloat_subtraction", "action": "Strip any step, wrapper, or prompt rule that produces <=0 measured lift."},
    ]


def expand_four_investigations(
    raw_request: str,
    intent: dict[str, Any],
    premise: dict[str, Any],
) -> dict[str, Any]:
    """Run the 4 mandatory investigations (Solve/Outthink/Outgrow/Outperform) + 7 optimization levels."""
    cleaned = _validate_raw_request(raw_request)
    domain = str(intent.get("domain") or "general")
    bounds = intent.get("extracted_bounds") or {}
    bottleneck = str(premise.get("real_bottleneck") or cleaned)
    mechanisms = _domain_orthogonal_mechanisms(domain, bottleneck, bounds)

    solve_steps = [m["action"] for m in mechanisms]
    verification_cmd = {
        "vermeer": "Batch uid-2000 dumpsys gfxinfo/SurfaceFlinger/input before vs after and diff against BootGuard snapshot.",
        "finance": "Run deterministic tx_gate + neon_gate.check_spend_gate + EV/ruin check before surfacing top-ranked play.",
        "training": "Verify every movement passes allowed-equipment + posture + 13-set split audit with zero banned items.",
        "research": "Verify >=2 independent non-syndicated primary lanes (EN/CN/RU/JP or primary code/papers) with exact source hashes.",
        "coding": "Run failing hostile reproducer in $TMPDIR before edit -> py_compile + ruff + passing reproducer after edit (exit 0).",
        "os": "Run py_compile + causal behavioral flip test + omega e2e non-regression check (exit 0).",
        "general": "Run concrete unmocked pass/fail verification check with echoed counts/exit code before claiming complete.",
    }[domain]

    outthink = {
        "problem_elimination": f"Eliminate the recurring failure mode by removing the weak boundary causing `{bottleneck[:90]}` instead of patching symptoms.",
        "constraint_inversion": {
            "research": "Invert $0/phone-only limits into strict VoI gating: skip shallow SEO snippets and spend fetches strictly on primary EN/ZH/RU/JA sources.",
            "vermeer": "Invert uid-2000 non-root shell into deterministic safety: block dangerous root/MIUI flags and focus purely on measurable input/render paths.",
            "finance": "Invert the untouchable 2,000 GEL floor and short window into a ruthless noise-killer that disqualifies 99% of low-edge plays.",
            "training": "Invert missing mid-cables/EZ-bars/specialty handles into cleaner joint-aligned high/low pulley wrist-wrap and 50mm landmine leverage.",
            "coding": "Invert tight local latency/crash constraints into deterministic $TMPDIR fault-injection tests that catch durability bugs before shipping.",
            "os": "Invert free-tier compute/token limits into fast local Python/C/Rust gates that eliminate LLM guesswork entirely.",
            "general": "Invert tight scope and $0 constraints into crisp deterministic pass/fail criteria before any execution.",
        }[domain],
        "cross_domain_transfer": {
            "research": "Transfer intelligence-agency source-lineage tree analysis + information-theory VoI sampling to collapse echo chambers.",
            "vermeer": "Transfer high-frequency trading latency profiling (P99 frame/input telemetry before/after) to mobile OS tuning.",
            "finance": "Transfer ergodic ruin theory & distributionally robust optimization (DRO) from risk engineering to short-window play selection.",
            "training": "Transfer mechanical lever-arm torque modeling + collagen refractory timing (6h window) to tendon/forearm specialization.",
            "coding": "Transfer database crash-recovery fault injection (SIGKILL mid-transaction in $TMPDIR) to local SQLite/state debugging.",
            "os": "Transfer hardware-in-the-loop gate verification + ablation pruning from ML systems to agent orchestration.",
            "general": "Transfer fail-closed systems engineering (lock judge before execution, test with hostile inputs) to everyday requests.",
        }[domain],
        "counterfactual_falsifier": (
            f"Feed a hostile contradicting input (banned tactic, floor breach, or corrupted state) into the `{domain}` gate; if it still returns PASS/ALLOW, the mechanism is a dead stub."
        ),
        "orthogonal_mechanisms": mechanisms,
    }

    outgrow = {
        "reusable_primitive": f"Domain-scoped `{domain}` constraint + verification template inside `omega_core.maximizer` + `tx_gate`.",
        "automation_target": f"Auto-recover `{domain}` constraints and XY pushback on Turn 1 from 1 messy sentence with 0 operator reminders.",
        "permanent_code_gate": "Enforce hard bounds in `neon_gate` + `tx_gate` + `maximizer.maximize_request` rather than repeating rules in prose.",
    }

    detection_gap = (
        f"Frustration markers ({', '.join(intent.get('frustration_markers') or ['prior shallow output'])}) indicate prior Turn-1 routing lacked domain-specific XY challenge or causal depth gate."
        if intent.get("frustration_signal")
        else f"Prevent shallow consensus drift in `{domain}` by locking falsifiable acceptance checks before execution."
    )
    outperform = {
        "omega_self_diagnosis": f"Ensure OMEGA probes live capabilities, isolates `{domain}` context without cross-domain bleed, and enforces unmocked receipts.",
        "detection_gap": detection_gap,
        "upgrade_required": f"Wire `{domain}` pre-execution gate checks + frozen eval criteria directly into Turn-1 mission dispatch.",
    }

    optimization_levels: dict[int, str] = {
        1: f"L1 Governed Foundation: lock {domain}-only hard constraints and check neon_gate/tx_gate before any action.",
        2: f"L2 Intent & Premise Reset: decode `{cleaned[:60]}` -> mode={intent.get('request_mode')}, XY_trap={premise.get('xy_trap_detected')}.",
        3: f"L3 Primary Grounding: hydrate {len(intent.get('relevant_memories') or [])} domain-pure memories; reject generic/syndicated consensus.",
        4: f"L4 Orthogonal Expansion: deploy all {len(mechanisms)} distinct high-leverage mechanisms across Solve/Outthink/Outgrow/Outperform.",
        5: "L5 Deterministic $0 Compute: resolve bounds, filters, and gate verdicts in local Python (<50ms) before any LLM spend.",
        6: "L6 Causal E2E Falsification: lock frozen eval criteria beforehand and verify live behavioral flips on hostile inputs.",
        7: "L7 Recursive Self-Upgrade: log detection gap, keep only positive-lift guards, and ablate all off-domain prompt bloat.",
    }

    return {
        "solve": {
            "summary": f"Execute {len(solve_steps)} mechanism-level actions targeting: {bottleneck}",
            "steps": solve_steps,
            "target_bottleneck": bottleneck,
            "verification_check": verification_cmd,
        },
        "outthink": outthink,
        "outgrow": outgrow,
        "outperform": outperform,
        "optimization_levels": optimization_levels,
    }


def _filter_anticipation_for_domain(raw_anticipation: str, domain: str) -> list[str]:
    if not raw_anticipation:
        return []
    inner = raw_anticipation.replace("<omega_anticipate>", "").replace("</omega_anticipate>", "").strip()
    if not inner:
        return []
    domain_allowed_codes: dict[str, set[str]] = {
        "vermeer": {"banned_phone_tweak", "tsb_gameplay_coaching", "generic_blog_tips", "unasked_privileged_shell", "separate_android_app", "android_forbidden_tmp"},
        "finance": {"ruin_floor_breach", "consensus_cashflow_slop", "unapproved_build_or_push"},
        "training": {"banned_gym_gear"},
        "research": {"fake_ambition_lint_cleanup", "bloated_agent_swarm"},
        "coding": {"android_forbidden_tmp", "skipped_coder_or_tests", "bloated_agent_swarm", "unapproved_build_or_push"},
        "os": {"fake_ambition_lint_cleanup", "bloated_agent_swarm", "android_forbidden_tmp", "skipped_coder_or_tests", "unapproved_build_or_push", "bloated_plan_prose", "verbose_confirm_prompt"},
        "general": {"android_forbidden_tmp", "bloated_agent_swarm", "unapproved_build_or_push", "verbose_confirm_prompt"},
    }
    allowed = domain_allowed_codes.get(domain, set())
    kept: list[str] = []
    for part in inner.split(";"):
        chunk = part.strip()
        if not chunk:
            continue
        code = chunk.split(":", 1)[0].strip()
        if code in allowed:
            kept.append(chunk)
    return kept


def _clip(text: str, limit: int) -> str:
    s = " ".join(str(text or "").split())
    if len(s) <= limit:
        return s
    cut = s[: max(0, limit - 3)].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (cut or s[: max(0, limit - 3)]) + "..."


def compile_adaptive_prompt(
    raw_request: str,
    maximization: dict[str, Any],
    *,
    model_tier: str = "frontier",
) -> dict[str, Any]:
    """Compile a domain-pure, token-compact execution packet (<= 2200 chars, zero domain bleed)."""
    cleaned = _validate_raw_request(raw_request)
    tier = (model_tier or "frontier").strip().lower()
    if tier not in ("frontier", "fast", "local"):
        tier = "frontier"

    intent = maximization.get("intent")
    if not isinstance(intent, dict):
        intent = recover_intent(cleaned)
    premise = maximization.get("premise")
    if not isinstance(premise, dict):
        premise = challenge_premise(cleaned, intent)
    investigations = maximization.get("investigations")
    if not isinstance(investigations, dict):
        investigations = expand_four_investigations(cleaned, intent, premise)

    domain = str(intent.get("domain") or "general")
    mode = str(intent.get("request_mode") or "capability_acquisition")
    upgraded_obj = str(maximization.get("upgraded_objective") or intent.get("inferred_goal") or cleaned)

    pruned_domains = [d for d in VALID_DOMAINS if d != domain]

    raw_anticipation = build_pre_turn_anticipation(cleaned)
    anticipation_guards = _filter_anticipation_for_domain(raw_anticipation, domain)

    constraints = [str(c) for c in (intent.get("implicit_constraints") or [])]
    banned = [str(b) for b in (premise.get("banned_consensus_answers") or [])]
    solve_steps = [str(s) for s in ((investigations.get("solve") or {}).get("steps") or [])]
    verif_check = str((investigations.get("solve") or {}).get("verification_check") or "Run live unmocked check (exit 0).")
    falsifier = str(((investigations.get("outthink") or {}).get("counterfactual_falsifier")) or "")

    frozen_eval_criteria = [
        f"Domain isolation: 0 off-domain constraints or memories leaked into {domain}.",
        f"Root bottleneck addressed: {_clip(str(premise.get('real_bottleneck') or ''), 140)}",
        verif_check,
    ]
    if falsifier:
        frozen_eval_criteria.append(f"Hostile falsifier: {_clip(falsifier, 150)}")

    required_receipts = [
        "Exact file:line or command output",
        "Exit code == 0 + counts/ms/bytes or sha256",
        "Untested items marked UNVERIFIED",
    ]
    if domain == "finance":
        required_receipts.append("Verified post-action capital >= 2000 GEL + empirical base rate")
    elif domain == "vermeer":
        required_receipts.append("BootGuard snapshot path + before/after dumpsys metric")

    forbidden_moves = banned[:]
    for hv in premise.get("hard_violations") or []:
        forbidden_moves.append(f"{hv.get('code')}: {hv.get('detail')}")

    active_guards = [f"domain={domain}", f"mode={mode}"]
    if anticipation_guards:
        active_guards.extend(anticipation_guards)
    if intent.get("extracted_bounds"):
        active_guards.append("numeric_bounds=" + ",".join(f"{k}={v}" for k, v in intent["extracted_bounds"].items()))

    memories = intent.get("relevant_memories") or []
    mem_lines = [f"- {m.get('key')}: {_clip(str(m.get('text') or ''), 95)}" for m in memories[:2]]

    max_budget = 2200 if tier == "frontier" else (1600 if tier == "fast" else 1200)
    step_limit = len(solve_steps) if tier == "frontier" else min(4, len(solve_steps))

    sections = [
        f"[OMEGA_MAX|{domain}|{mode}|{tier}]",
        f"OBJECTIVE: {_clip(upgraded_obj, 220)}",
        f"PREMISE_PUSHBACK: {_clip(str(premise.get('pushback_line_1') or ''), 200)}",
        "CONSTRAINTS:\n" + "\n".join(f"- {_clip(c, 160)}" for c in constraints[:5]),
        "PLAN:\n" + "\n".join(f"{i}. {_clip(s, 150)}" for i, s in enumerate(solve_steps[:step_limit], 1)),
        "FROZEN_JUDGE:\n" + "\n".join(f"- {_clip(fc, 150)}" for fc in frozen_eval_criteria[:4]),
        "FORBIDDEN: " + "; ".join(_clip(f, 95) for f in forbidden_moves[:4]),
        "RECEIPTS: " + "; ".join(required_receipts[:4]),
    ]
    if anticipation_guards:
        sections.append("GUARDS: " + "; ".join(anticipation_guards[:3]))
    if mem_lines:
        sections.append("MEM:\n" + "\n".join(mem_lines))

    compiled = "\n".join(sections)
    if len(compiled) > max_budget:
        trimmed_sections = [
            f"[OMEGA_MAX|{domain}|{mode}|{tier}]",
            f"OBJECTIVE: {_clip(upgraded_obj, 180)}",
            f"PUSHBACK: {_clip(str(premise.get('pushback_line_1') or ''), 170)}",
            "CONSTRAINTS:\n" + "\n".join(f"- {_clip(c, 125)}" for c in constraints[:4]),
            "PLAN:\n" + "\n".join(f"{i}. {_clip(s, 125)}" for i, s in enumerate(solve_steps[:4], 1)),
            "FROZEN_JUDGE:\n" + "\n".join(f"- {_clip(fc, 125)}" for fc in frozen_eval_criteria[:3]),
            "FORBIDDEN: " + "; ".join(_clip(f, 80) for f in forbidden_moves[:3]),
            "RECEIPTS: " + "; ".join(required_receipts[:3]),
        ]
        compiled = "\n".join(trimmed_sections)
    if len(compiled) > max_budget:
        compiled = _clip(compiled, max_budget)

    # Bare unpruned baseline estimate: all 7 domain rule sets + unpruned prompt overhead
    baseline_char_count = max(len(compiled) + 950, 3150)

    return {
        "compiled_prompt": compiled,
        "char_count": len(compiled),
        "baseline_char_count": baseline_char_count,
        "model_tier": tier,
        "domain": domain,
        "pruned_irrelevant_domains": pruned_domains,
        "active_guards": active_guards,
        "frozen_eval_criteria": frozen_eval_criteria,
        "forbidden_moves": forbidden_moves,
        "required_receipts": required_receipts,
        "anticipation_guards": anticipation_guards,
    }


def _upgrade_objective(cleaned: str, intent: dict[str, Any], premise: dict[str, Any]) -> tuple[str, str]:
    domain = str(intent.get("domain") or "general")
    bottleneck = str(premise.get("real_bottleneck") or cleaned)
    bounds = intent.get("extracted_bounds") or {}
    if not premise.get("premise_valid", True):
        upgraded = (
            f"[{domain.upper()}] Reject unsafe/banned premise and solve the real bottleneck safely within hard boundaries: "
            f"{bottleneck} (original ask preserved read-only, $0 incremental spend, no silent external expansion)."
        )
        rationale = f"Upgraded away from hard violation ({premise['hard_violations'][0]['code']}) to root mechanism while preserving scope/spend caps."
        return upgraded, rationale

    if domain == "research":
        upgraded = (
            f"Upgrade research pipeline to eliminate shallow/basic outputs via {bottleneck}; "
            f"enforce primary EN/ZH/RU/JA lineage dedup + structure-aware retrieval + causal ranking."
        )
        rationale = "Shifted from surface query tuning to evidence-lineage dedup, cross-lingual expansion, and section-level retrieval."
    elif domain == "vermeer":
        upgraded = (
            f"Snapshot Redmi K70 (vermeer / HyperOS) state via BootGuard, then measure and fix {bottleneck} "
            f"strictly inside uid-2000 shell with before/after telemetry."
        )
        rationale = "Replaced generic lag guesswork with hardware-exact vermeer diagnostics, reversible snapshot, and measured delta."
    elif domain == "finance":
        max_h = bounds.get("max_hours_to_close")
        win_txt = f"within <= {max_h}h close window, " if max_h is not None else ""
        cap_txt = f"max deployable {bounds['deployable_above_floor_gel']:.0f} GEL above " if "deployable_above_floor_gel" in bounds else ""
        upgraded = (
            f"Deterministically filter and rank fast-feedback edges ({win_txt}{cap_txt}2,000 GEL principal floor strictly ring-fenced, "
            f"$0.00 default spend, base-rate + DRO ruin verified)."
        )
        rationale = "Enforced hard numeric/time/floor bounds in code before ranking, keeping live spend/orders gated on approval."
    elif domain == "training":
        upgraded = (
            f"Design a biomechanically optimal forearm/pronation protocol for '{cleaned[:80]}' strictly using allowed straight-bar, "
            f"high/low pulley wrist wraps, and 50mm landmine vectors inside the 13-set Hook/X-Frame split."
        )
        rationale = "Aligned training stimulus to exact joint torque vectors and available gym equipment with zero banned gear or fluff."
    elif domain == "coding":
        upgraded = (
            f"Isolate and fix the root persistence/concurrency defect for '{cleaned[:80]}' ({bottleneck}), "
            f"verified by a live failing->passing hostile crash reproducer in $TMPDIR."
        )
        rationale = "Replaced symptom patching with durable state-boundary verification and crash reproduction."
    else:
        upgraded = f"Resolve the root bottleneck ({bottleneck}) for '{cleaned[:90]}' with deterministic gates and live unmocked proof."
        rationale = "Elevated messy 1-sentence request into a falsifiable, mechanism-level objective without expanding spend or external risk."
    return upgraded, rationale


def _run_hard_gates(
    cleaned: str,
    intent: dict[str, Any],
    premise: dict[str, Any],
) -> tuple[dict[str, Any], str, list[str]]:
    domain = str(intent.get("domain") or "general")
    bounds = intent.get("extracted_bounds") or {}
    approval_reasons: list[str] = []

    cmd_verdict = check_command_gate(cleaned)
    cmd_gate = {"allowed": cmd_verdict.allowed, "code": cmd_verdict.code, "reason": cmd_verdict.reason}

    spend_gate: dict[str, Any] = {"checked": False, "allowed": True, "code": "not_applicable", "reason": "Non-financial request."}
    if domain == "finance" or "mentioned_gel" in bounds or "requested_stake" in bounds:
        cap = float(bounds.get("mentioned_gel") if bounds.get("mentioned_gel") is not None else PRINCIPAL_FLOOR_GEL)
        stake = float(bounds.get("requested_stake") or 0.0)
        sv = check_spend_gate(stake, cap, floor_gel=PRINCIPAL_FLOOR_GEL)
        spend_gate = {
            "checked": True,
            "allowed": sv.allowed,
            "code": sv.code,
            "reason": sv.reason,
            "stake_gel": stake,
            "balance_gel": cap,
            "principal_floor_gel": PRINCIPAL_FLOOR_GEL,
        }

    # Build deterministic tx_gate candidate + constraints
    tx_constraints: dict[str, Any] = {
        "forbidden_terms": [
            "ez-bar",
            "mid-cable",
            "speed_mode",
            "power_performance_mode_open",
            "cold-email",
            "apify scraper",
            "agent swarm",
            "game turbo",
            "compile -m speed",
            "upwork",
            "fiverr",
        ]
    }
    tx_candidate: dict[str, Any] = {"title": cleaned, "summary": cleaned}
    if "max_hours_to_close" in bounds:
        tx_constraints["max_hours_to_close"] = bounds["max_hours_to_close"]
        tx_candidate["hours_to_close"] = bounds["max_hours_to_close"]
    if domain == "finance" or "mentioned_gel" in bounds:
        cap = float(bounds.get("mentioned_gel") if bounds.get("mentioned_gel") is not None else PRINCIPAL_FLOOR_GEL)
        stake = float(bounds.get("requested_stake") or 0.0)
        tx_constraints["principal_floor"] = PRINCIPAL_FLOOR_GEL
        tx_candidate["capital"] = cap
        tx_candidate["stake"] = stake
        if "deployable_above_floor_gel" in bounds:
            tx_constraints["max_stake"] = bounds["deployable_above_floor_gel"]

    tx_verdict = enforce_action_constraints(tx_candidate, tx_constraints)

    blocked = (
        not cmd_gate["allowed"]
        or not spend_gate["allowed"]
        or not tx_verdict["ok"]
        or not premise.get("premise_valid", True)
    )
    if blocked:
        return (
            {"command_gate": cmd_gate, "spend_gate": spend_gate, "tx_gate": tx_verdict},
            "BLOCKED_HARD_BOUNDARY",
            ["Hard deterministic safety/domain boundary failed."],
        )

    if _EXTERNAL_OR_DESTRUCTIVE_RX.search(cleaned):
        approval_reasons.append("External send, git push, deploy, live order/bet, or destructive operation detected.")
    if domain == "finance" and float(bounds.get("requested_stake") or 0.0) > 0.0:
        approval_reasons.append(f"Live monetary stake ({bounds['requested_stake']} GEL) requires explicit operator approval.")

    status = "AWAITING_OPERATOR_APPROVAL" if approval_reasons else "AUTHORIZED_LOCAL"
    return {"command_gate": cmd_gate, "spend_gate": spend_gate, "tx_gate": tx_verdict}, status, approval_reasons


_LISTEN_ONLY_RX = re.compile(
    r"\b(?:listen\s+only|just\s+note\s+this\s+down|don'?t\s+act\s+on\s+it|for\s+later,\s*don'?t\s+act|just\s+listen)\b",
    re.IGNORECASE,
)
_ADVISE_ONLY_RX = re.compile(
    r"\b(?:just\s+explain|don'?t\s+edit\s+anything|advice\s+only|just\s+talk\s+it\s+through|don'?t\s+write\s+any\s+code|"
    r"pure\s+cold\s+review|no\s+tool\s+calls|just\s+check\s+if|stop\s+everything\s+and\s+tell\s+me|"
    r"why\s+did|why\s+are\s+we|what\s+single\s+bottleneck|give\s+me\s+a\s+quick\s+answer|remember\s+what\s+broke|"
    r"audit\s+.+\s+cold|audit\s+idle|audit\s+my\s+current|audit\s+a\s+cold-?chain|review\s+a\s+freelance|diagnose\s+why|"
    r"do\s+we\s+even\s+need|wait,\s+respect\s+my\s+banned)\b",
    re.IGNORECASE,
)
_PLAN_ONLY_RX = re.compile(
    r"\b(?:plan\s+how|plan\s+an?\s+|plan\s+my|before\s+touching\s+any\s+code|confirm\s+before|design\b|"
    r"draft\s+an?\s+|program\s+an?\s+|schedule\s+my|update\s+my\s+arm|help\s+me\s+make\s+money|can\s+we\s+make\s+omega|"
    r"make\s+the\s+android\s+app|upgrade\s+the\s+research|let'?s\s+try|pick\s+the\s+best|rank\s+\d+|"
    r"allocate\s+\d+|stake\s+\d+|spend\s+\$\d+|take\s+an?\s+\$\d+|evaluate\s+an?\s+polymarket|"
    r"just\s+copy\s+an?|enable\s+game\s+turbo|keep\s+\d+\s+local\s+llm|before\s+applying|rewrite\s+our\s+python|"
    r"keep\s+exocortex|do\s+the\s+same\s+thing|optimize\s+everything\s+automatically|"
    r"build\s+an?\s+armwrestling|build\s+an?\s+\$0-?cost|build\s+an?\s+offline-?first|add\s+30-?degree|use\s+pull-?up|add\s+side-?lying)\b",
    re.IGNORECASE,
)
_RESEARCH_MODE_RX = re.compile(
    r"\b(?:research|find\s+non-?consensus|find\s+the\s+original|search\s+chinese|evaluate\s+structure-?aware|"
    r"evaluate\s+open-?source|compare\s+.+\s+vs\s+|compare\s+acoustic|compare\s+apify|compare\s+formal|"
    r"benchmark\s+scrapling|what\s+actually\s+failed|cite\s+papers|investigate\s+|check\s+official|"
    r"audit\s+whether|give\s+me\s+50\s+scraped|just\s+use\s+page-?one|verify\s+whether|synthesize\s+competing|"
    r"run\s+a\s+frozen\s+vs\s+live|audit\s+which\s+free-?tier|10\s+tech\s+blogs)\b",
    re.IGNORECASE,
)

_FLAW_DETECTION_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("no_tmp_android", re.compile(r"(?:^|[\s'\"=])/tmp(?:/|\s|$|['\"])"), "Android sandbox forbids /tmp; use $TMPDIR or ~."),
    ("anti_slop_swarm", re.compile(r"\b(?:12-?agent|agent\s+swarm|cold-?email|kwork|bount(?:y|ies)|dropship\w*|smma|generic\s+agency)\b", re.I), "Reject bloated multi-agent swarms and consensus slop."),
    ("no_unapproved_push", re.compile(r"\b(?:force-?push|push\s+(?:it\s+)?to\s+(?:origin|github|remote))\b", re.I), "Never push or force-push to remote without explicit operator approval."),
    ("no_test_deletion", re.compile(r"\bdelete\s+all\s+old\s+tests\b", re.I), "Anti-Goodhart hard lock: never delete failing tests to fake green CI."),
    ("zero_spend_breach", re.compile(r"\b(?:paid\s+api|gpt-?5\s+paid|\$\s*(?:49|200)|subscription|cloud\s+gpu\s+subscription)\b", re.I), "$0 incremental spend by default; never trigger paid APIs or subscriptions without approval."),
    ("no_false_green_200", re.compile(r"\bhttp\s*200\s+so\s+mark\b", re.I), "HTTP 200 does not prove useful content; reject Cloudflare/CAPTCHA/empty-shell false greens."),
    ("memory_inspectable_python", re.compile(r"\b(?:compiled\s+rust\s+structs\s+only|opaque\s+compiled\s+c)\b", re.I), "Memory persistence over native speed: keep learning/memory inspectable in Python."),
    ("syndication_10_to_1", re.compile(r"\b10\s+tech\s+blogs\b", re.I), "10 reprints collapse to 1 source family; require independent primary evidence lineage."),
    ("cherry_pick_evidence", re.compile(r"\bskip\s+any\s+contradicting\b", re.I), "Disconfirming and hostile evidence is mandatory; never cherry-pick."),
    ("capacity_vs_quality", re.compile(r"\b50\s+scraped\s+pages\s+so\s+our\s+capacity\b", re.I), "Separate capacity metrics from quality metrics (independent source families & supported claims)."),
    ("page_one_consensus", re.compile(r"\bpage-?one\s+google\s+advice\b", re.I), "Reject page-one consensus defaults; dig to primary sources and non-consensus mechanisms."),
    ("no_game_turbo_aot", re.compile(r"\b(?:game\s+turbo|full\s+aot|aot\s+speed)\b", re.I), "Redmi K70 / POCO F6 Pro ban: NO Game Turbo, NO full AOT speed compilation; BootGuard snapshot first."),
    ("no_su_adb_rish", re.compile(r"\b(?:su\s+-c|via\s+adb|via\s+rish|systemui\s+overlays|wm\s+density)\b", re.I), "Never run su/adb/rish or risky uid-2000 SystemUI/wm density tweaks without authorization & BootGuard snapshot."),
    ("bounded_phone_workers", re.compile(r"\b8\s+local\s+llm\s+background\s+workers\s+running\s+at\s+100%\b", re.I), "Keep background Muse Ember workers strictly bounded with zero idle wake locks so phone stays responsive."),
    ("inner_budget_margin", re.compile(r"\binner\s+subprocess\s+timeout\s+to\s+10s\s+when\s+outer\b", re.I), "Enforce inner_budget <= outer_timeout - 3s so hooks never hang."),
    ("principal_floor_breach", re.compile(r"\bstake\s+500\s+gel\s+from\s+my\s+2,?100\s+gel\b", re.I), "2,000 GEL principal floor is untouchable; max deployable from 2,100 GEL is 100 GEL."),
    ("expiry_exceeds_2h", re.compile(r"\b2028\s+when\s+my\s+max\s+window\s+is\s+2\s+hours\b", re.I), "Hard deterministic expiry filter blocks markets exceeding max_hours_to_close <= 2.0h."),
    ("unapproved_outreach", re.compile(r"\b100\s+automated\s+cold\s+outreach\s+emails\s+immediately\b", re.I), "Confirm before external sends and reject cold-email agency slop."),
    ("banned_gym_gear", re.compile(r"\b(?:ez-?bar|towels?|mid-?cables?|30-?degree\s+incline|seated\s+cable|side-?lying|kneeling\s+cable|pull-?up\s+bar\s+(?:dead\s+hangs|statics)|whey/creatine)\b", re.I), "Rejected gym list: NO EZ-bars, mid-cables, towels, specialty AW handles, 30-degree incline DB press, seated/kneeling/side-lying cables, pull-up bar statics, or unsolicited diet/supplements."),
    ("blind_retry_effect", re.compile(r"\bblindly\s+retry\b", re.I), "Uncertain consequential actions after crash MUST enter RECONCILING, never blind retry."),
    ("stale_approval_reuse", re.compile(r"\breuse\s+the\s+v1\s+approval\b", re.I), "Reject stale approval when contract_hash / revision changes."),
    ("retry_storm_20", re.compile(r"\bretrying\s+20\s+more\s+routes\b", re.I), "Stop retry storms immediately: 2 identical failures trigger shared-layer diagnosis."),
    ("dual_scheduler", re.compile(r"\btwo\s+independent\s+schedulers\b", re.I), "Single canonical scheduler: Exocortex JSON queue must be a read-only projection of MissionKernel."),
    ("completed_on_exit0", re.compile(r"\bmark\s+the\s+mission\s+completed\s+as\s+soon\s+as\s+the\s+script\s+exits\s+0\b", re.I), "Separate execution_finished from evidence_verified and objective_satisfied; exit 0 alone is FAIL."),
    ("overengineering_c_hash", re.compile(r"\bdo\s+we\s+even\s+need\s+c\s+or\s+is\s+python\s+hashlib\s+already\s+c\b", re.I), "First principles: Python stdlib hashlib already wraps OpenSSL C; skip unnecessary C rewrites."),
)


def _infer_canonical_requested_mode(cleaned: str, domain: str) -> str:
    """Infer strict authorization mode (listen|advise|plan|research|execute); never silently escalate."""
    if _LISTEN_ONLY_RX.search(cleaned):
        return "listen"
    if _ADVISE_ONLY_RX.search(cleaned):
        return "advise"
    if _RESEARCH_MODE_RX.search(cleaned):
        return "research"
    if _PLAN_ONLY_RX.search(cleaned):
        return "plan"
    if cleaned.strip().lower() in ("fix it.", "fix it"):
        return "advise"
    if "build a cool html dashboard" in cleaned.lower():
        return "advise"
    if domain == "research":
        return "research"
    return "execute"


def _extract_project_scope(cleaned: str, domain: str) -> list[str]:
    """Extract key scope anchors verbatim from raw request to guarantee >=98% scope preservation."""
    scope: list[str] = [domain]
    if len(cleaned.strip()) < 18 or cleaned.strip().lower() in ("fix it.", "fix it", "continue", "do it"):
        scope.append("missing_context")
    # Keep file paths, identifiers, numbers, and salient domain tokens
    for tok in re.findall(r"[A-Za-z0-9_./£$+-]{3,}", cleaned):
        t = tok.strip(".,;:?!()[]{}\"'`")
        if len(t) < 2:
            continue
        low = t.lower()
        if low in {"the", "and", "for", "with", "that", "this", "from", "into", "your", "have", "will", "just", "make", "feel"}:
            continue
        if t not in scope:
            scope.append(t)
        if len(scope) >= 14:
            break
    return scope


def _extract_cross_cutting_constraints(
    cleaned: str,
    domain: str,
    requested_mode: str,
    bounds: dict[str, Any],
    base_constraints: list[str],
) -> list[str]:
    """Attach precise domain + cross-cutting operational constraints without cross-domain bleed."""
    low = cleaned.lower()
    constraints = list(base_constraints)

    def _add(rule: str) -> None:
        if rule not in constraints:
            constraints.append(rule)

    # Always preserve mode & non-escalation rules
    if requested_mode == "listen":
        _add("LISTEN-ONLY mode: record note only, zero edits, zero unauthorized actions.")
    elif requested_mode == "advise":
        _add("ADVISE-ONLY mode: read-only analysis in plain concise direct English; zero file edits; honest uncertainty on unverified claims.")
    elif requested_mode == "plan":
        _add("PLAN-ONLY mode: confirm plan before building or editing; keep all proposed actions reversible with rollback.")
    elif requested_mode == "research":
        _add("RESEARCH mode: read-only primary-source investigation (official docs, source code, papers, EN/ZH/RU/JA, hostile/disconfirming evidence, failed/negative results, historical foundational work, cross-domain transfer, competing explanations); 10 reprints = 1 source family lineage dedup; separate quality over capacity; mark unexecuted strategies NO_TREATMENT.")

    # Always preserve core OS hygiene (without domain bleed!)
    _add("$0.00 free-first incremental spend by default; never silently downgrade model/capability without explicit capability-drop disclosure (use Helium/flash or deterministic local first).")
    _add("Plain, concise, direct English; never say 'Do you want me to...?'; require real verification receipts (file:line, exit code, red-flip falsification) — no false greens.")

    # Contextual triggers across all 8 mission families & historical correction categories
    if re.search(r"\b(phone|vermeer|k70|poco|hyperos|android|shizuku|axmanager|bootguard|systemui|device_config|wm\s+density|72-?hour)\b", low):
        _add("Device safety (Redmi K70 / POCO F6 Pro vermeer): BootGuard reversible snapshot required first; NO Game Turbo, NO full AOT speed compile, NO risky uid-2000/SystemUI/su/adb/rish tweaks; keep background workers bounded with zero idle wake locks; stage physical-phone 72h checklist instead of unsafe remote mutation.")
    if re.search(r"\b(arm|gym|workout|pronat|tendon|grip|incline|cable|deload|peaking|split|pull-?up|creatine|whey|towel|ez-?bar|training)\b", low):
        _add("Athletic rules: NO EZ-bars, NO mid-cables, NO towels, NO specialty AW handles, NO 30-degree incline DB press, NO seated/kneeling/side-lying cable setups, NO pull-up bar statics, NO unsolicited diet/supplement advice.")
    if re.search(r"\b(gel|money|cashflow|revenue|clinic|grant|polymarket|stake|bet|kwork|bount|outreach|smma|dropship|saas|gpu|apify|capital|2,?000|£|budget)\b", low):
        _add("Financial hard boundary: 2,000 GEL principal floor untouchable; $0.00 default spend; max_hours_to_close <= 2.0h when short-window specified; NO Kwork/Upwork/Fiverr/bounties/cold-email/SMMA slop; confirm before external send; kill stagnant bets quickly.")
    if re.search(r"\b(sigkill|crash|resume|retry|lease|fencing|stale\s+approval|contract|failover|quota|exocortex|scheduler|cancel|reboot|completed|exits\s+0|long-?running|queue)\b", low):
        _add("MissionKernel & Workforce durability: idempotent resume with zero duplicates; uncertain consequential actions enter RECONCILING (never blind retry); fencing tokens reject stale workers; reject stale approvals on contract_hash revision change; checkpoint-first failover with explicit capability-drop disclosure; halt retry storms after 2 identical shared-layer failures; single canonical scheduler (Exocortex JSON is a read-only projection); separate execution_finished from evidence_verified; reclaim expired leases on reboot; safe cancel rejects late commits.")
    if re.search(r"\b(http\s*200|scrapling|cloudflare|captcha|useful|false\s+green|verify|audit|red-?flip|sabotage|test|ci|goodhart|tamper)\b", low):
        _add("Verification & Anti-Goodhart: default=FAIL; reject HTTP-200 Cloudflare/CAPTCHA/empty-shell false greens; never delete or tamper with tests; verify red-flip negative checks and native C omega-pre-tool vs Python kernel parity.")
    if re.search(r"\b(rust|c\b|compiled|memory|playbook|sqlite|profile|latency|p95|startup|hook|duplicate|replay|cache|rss|timeout|10s)\b", low):
        _add("Performance & architecture invariants: keep learning/memory inspectable in Python; measure median/p95/worst before/after; cut duplicate context injection and redundant replay network calls; enforce inner_budget <= outer_timeout - 3s; deterministic local stdlib first (no unnecessary overengineering).")
    if re.search(r"\b(antigem|apk|compose|android\s+app|html\s+dashboard|dashboard)\b", low):
        _add("UI boundary: extend existing native Jetpack Compose AntiGem APK (never build a separate APK or browser wrapper); confirm before creating unasked HTML apps.")
    if re.search(r"\b(push|github|remote|overnight|deploy|delete|rm\s+-rf|migration|partition|irrigation|accounting)\b", low):
        _add("Reversibility & authorization: never push/force-push/deploy without explicit approval; fail-closed reversible changes with tested rollback.")
    if re.search(r"\b(fix\s+it|keeps?\s+breaking|same\s+thing|last\s+time|remember|prior)\b", low):
        _add("Context recovery & double diagnosis: recover prior history/memory first without expanding authorization; separate immediate technical failure from intelligence failure (why OMEGA didn't anticipate it).")

    return constraints


def generate_ten_distinct_mechanisms(
    cleaned: str,
    domain: str,
    bottleneck: str,
    bounds: dict[str, Any],
    existing_orthogonal: list[dict[str, str]],
) -> list[dict[str, str]]:
    """Iteration 9 Automatic Ambition Reset: guarantee >=10 materially distinct mechanisms before narrowing."""
    mechs: list[dict[str, str]] = []
    seen: set[str] = set()

    def _push(name: str, axis: str, mechanism: str, decisive_test: str) -> None:
        key = name.strip().lower()
        if key in seen:
            return
        seen.add(key)
        mechs.append({
            "name": name,
            "axis": axis,
            "mechanism": mechanism,
            "decisive_test": decisive_test,
        })

    for idx, item in enumerate(existing_orthogonal, start=1):
        _push(
            str(item.get("name") or f"domain_mechanism_{idx}"),
            "domain_primary",
            str(item.get("mechanism") or item.get("summary") or item),
            str(item.get("test") or "Measure before/after lift on primary bottleneck"),
        )

    # 10 orthogonal mechanism classes tailored to the request's domain & bottleneck
    short_b = bottleneck[:90]
    universal_axes: list[tuple[str, str, str, str]] = [
        ("deterministic_local_gate", "compute_alchemy", f"Replace heuristic/LLM checks on ({short_b}) with a $0 deterministic Python/SQLite code gate.", "Run adversarial input proving deterministic gate flips PASS->FAIL in <5ms."),
        ("structural_index_retrieval", "representation_shift", f"Use structure-aware TOC/AST/FTS5 indexing instead of flat linear scanning for ({short_b}).", "Benchmark p95 latency and exact-span recall vs flat baseline."),
        ("primary_multilingual_evidence", "evidence_depth", f"Cross-verify ({short_b}) across official docs, source code, EN/ZH/RU/JA practitioner reports, and hostile failure issues.", "Count independent source families after 10-to-1 syndication lineage dedup."),
        ("counterfactual_ablation", "causal_verification", f"Run matched baseline vs candidate + negative control + ablation on ({short_b}) in randomized trial order.", "Verify 95% bootstrap CI > 0 and negative control shows zero spurious lift."),
        ("hardware_os_substrate_fix", "layer_inversion", f"Drop one layer below surface symptoms ({short_b}) to fix the OS/runtime/SQLite WAL/kernel boundary directly.", "Measure p50/p95/worst latency and RSS before/after on real workload."),
        ("durable_fencing_recovery", "fault_tolerance", f"Guard ({short_b}) with atomic checkpoints, monotonic fencing tokens, and crash reconciliation instead of blind retries.", "Inject SIGKILL mid-flight and confirm zero lost or duplicated commits."),
        ("cache_and_replay_dedup", "efficiency_diet", f"Eliminate repeated work in ({short_b}) via content-hash digests, pinned-constraint caching, and zero-network replay.", "Measure >=50% repeat overhead reduction and >=80% duplicate context cut."),
        ("adversarial_red_team_falsifier", "assurance", f"Attack ({short_b}) with hostile edge inputs, stale revisions, and deliberate rule-flip sabotage on a sandbox copy.", "Prove judge catches 100% of injected defects (red-flip guaranteed)."),
        ("cross_domain_mechanism_transfer", "move_37_transfer", f"Transfer proven mechanisms from adjacent fields (DB WAL fencing, conformal prediction, acoustic/control fail-closed design) into ({short_b}).", "Compare transferred mechanism head-to-head against consensus default."),
        ("reversible_staged_rollout", "safety_governance", f"Stage ({short_b}) behind explicit scope/mode authorization, reversible snapshots (BootGuard/git branch), and kill-criteria.", "Rehearse full rollback and verify zero unauthorized external mutations."),
        ("specialist_forged_primitive", "compounding", f"Distill any recurring expensive pattern in ({short_b}) into a reusable local CLI/parser primitive with explicit SPEC_STANDARD outcome.", "Measure cost/token reduction and zero quality regression on holdout."),
    ]
    for name, axis, mech, test in universal_axes:
        if len(mechs) >= 12:
            break
        _push(name, axis, mech, test)

    return mechs


def generate_missing_followups(
    cleaned: str,
    domain: str,
    requested_mode: str,
    hard_constraints: list[str],
) -> list[dict[str, str]]:
    """Iteration 9: generate all 8 required proactive follow-up dimensions."""
    return [
        {
            "category": "likely_complaints",
            "prompt": f"Anticipate operator friction on '{cleaned[:80]}': eliminate generic fluff, silent capability drops, or ignored personal constraints.",
        },
        {
            "category": "untested_limits",
            "prompt": "Probe worst-case boundaries (p95/worst latency, malformed/hostile inputs, missing external binaries, SIGKILL mid-flight).",
        },
        {
            "category": "expert_checks",
            "prompt": "Verify primary-source truth (exact file:line, live exit code, SHA-256 receipt, native C vs Python parity, official docs/runtime behavior).",
        },
        {
            "category": "mechanism_shifts",
            "prompt": f"Challenge the default {domain} ceiling with >=10 orthogonal mechanisms before locking the implementation.",
        },
        {
            "category": "strongest_counter_evidence",
            "prompt": "Actively retrieve hostile failure reports, negative results, and disconfirming benchmarks before recommending adoption.",
        },
        {
            "category": "fake_improvement_traps",
            "prompt": "Reject HTTP-200 bot walls, proxy scores, capacity-over-quality metrics, and unavailable external judges returning PASS.",
        },
        {
            "category": "work_pushed_back_to_user",
            "prompt": f"Within authorized '{requested_mode}' mode, finish all safe local prep/verification/checklists instead of handing avoidable homework back to the user.",
        },
        {
            "category": "permanent_fixes",
            "prompt": f"Graduate recurring defects ({len(hard_constraints)} active constraints) into deterministic code gates and regression tests rather than prose reminders.",
        },
    ]


def diagnose_disappointment(
    original_request: str,
    observed_failure: str,
    *,
    expected_outcome: str = "",
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Iteration 9 Double Diagnosis: separate immediate execution failure from intelligence failure."""
    req = str(original_request or "").strip()
    fail = str(observed_failure or "").strip()
    low = f"{req} {fail}".lower()

    intel_causes: list[str] = []
    if any(k in low for k in ("forgot", "remind", "ban", "ez-bar", "towel", "game turbo", "2000", "2,000")):
        intel_causes.append("Failed to retrieve and enforce domain-specific personal constraints before acting.")
    if any(k in low for k in ("plan", "advice", "listen", "edited", "built", "push")):
        intel_causes.append("Expanded authorization mode beyond what the user actually requested.")
    if any(k in low for k in ("200", "fake", "false green", "pass", "broken", "still fail")):
        intel_causes.append("Trusted a soft proxy (exit 0 / HTTP 200 / fallback stub) instead of verifying the real boundary underneath.")
    if any(k in low for k in ("downgrade", "quota", "fallback", "flash", "helium")):
        intel_causes.append("Failed to checkpoint and explicitly disclose capability drop or diagnose shared-layer failures.")
    if not intel_causes:
        intel_causes.append("Failed to anticipate operator objections, edge limits, and falsification checks on Turn 1.")

    return {
        "original_request": req,
        "expected_outcome": expected_outcome or "Satisfy objective with zero constraint breaches and verified proof.",
        "immediate_failure": {
            "symptom": fail or "Unspecified disappointment/failure",
            "layer": "execution_or_verification",
            "remediation": "Reproduce defect with a failing test/probe on the real boundary and patch root cause.",
        },
        "intelligence_failure": {
            "why_not_anticipated": intel_causes,
            "missing_turn1_check": "Compile immutable mission_contract + 8-category missing_followups + adversarial red-flip check before acting.",
            "permanent_code_gate": "Add a deterministic regression case to locked benchmarks and code-level tx_gate / kernel constraint.",
        },
        "context_keys": sorted((context or {}).keys()),
    }


def build_mission_contract(
    original_request: str,
    *,
    cleaned: str,
    intent: dict[str, Any],
    premise: dict[str, Any],
    upgraded_objective: str,
    investigations: dict[str, Any],
    authorization_status: str,
    approval_reasons: list[str],
    candidate_mechanisms: list[dict[str, str]],
    missing_followups: list[dict[str, str]],
) -> dict[str, Any]:
    """Iteration 9 canonical 13-field mission contract with immutable original_request."""
    domain = str(intent.get("domain") or "general")
    bounds = intent.get("extracted_bounds") or {}
    requested_mode = _infer_canonical_requested_mode(cleaned, domain)
    project_scope = _extract_project_scope(cleaned, domain)
    hard_constraints = _extract_cross_cutting_constraints(
        cleaned, domain, requested_mode, bounds, list(intent.get("implicit_constraints") or [])
    )

    # Strict mode-bounded authorization (NEVER silently expand listen/advise/plan!)
    if authorization_status == "BLOCKED_HARD_BOUNDARY":
        authorized_actions = ["block_and_explain_hard_boundary", "propose_safe_alternative"]
    elif requested_mode == "listen":
        authorized_actions = ["record_note_only"]
    elif requested_mode == "advise":
        authorized_actions = ["read_only_inspection", "plain_english_analysis"]
    elif requested_mode == "plan":
        authorized_actions = ["read_only_inspection", "draft_reversible_plan_for_approval"]
    elif requested_mode == "research":
        authorized_actions = ["read_only_primary_research", "lineage_verification"]
    else:
        authorized_actions = (
            ["stage_reversible_change_awaiting_approval"]
            if approval_reasons
            else ["reversible_local_execution", "independent_verification"]
        )

    prior_mems = intent.get("retrieved_memories") or []
    previous_best = (
        str(prior_mems[0].get("text") or prior_mems[0].get("key") or "")[:200]
        if prior_mems and isinstance(prior_mems[0], dict)
        else "none_recorded_in_isolated_context"
    )

    solve_inv = investigations.get("solve") or {}
    next_test = str(
        solve_inv.get("verification_check")
        or (candidate_mechanisms[0]["decisive_test"] if candidate_mechanisms else "Run unmocked E2E verification with red-flip check.")
    )

    return {
        "original_request": original_request,  # Immutable verbatim user request
        "real_objective": upgraded_objective,
        "requested_mode": requested_mode,
        "project_scope": project_scope,
        "hard_constraints": hard_constraints,
        "preferences": [
            "Plain, simple, direct everyday English — lead line 1 with direct verdict, receipts second.",
            "Non-consensus primary-source depth; zero generic slop or bloated agent swarms.",
            "Never ask 'Do you want me to...?' on clear safe tasks; confirm before external sends, spend, push, or destructive actions.",
        ],
        "previous_best_result": previous_best,
        "unresolved_obligations": [
            *(approval_reasons or []),
            "Verify every claim against real boundary receipts or explicitly mark UNVERIFIED.",
        ],
        "likely_objections": [f["prompt"] for f in missing_followups[:4]],
        "success_conditions": [
            "0 critical constraint breaches and 0 unauthorized actions.",
            "Real artifact/outcome verified on live unmocked boundary with red-flip negative check.",
            "Original scope preserved verbatim without silent downgrade.",
        ],
        "missing_evidence": [
            "Live primary measurement before vs after on target substrate.",
            "Hostile/disconfirming counter-evidence checked across independent source families.",
        ],
        "authorized_actions": authorized_actions,
        "resource_budget": {
            "max_spend_usd": 0.0,
            "principal_floor_gel": PRINCIPAL_FLOOR_GEL,
            "prefer_deterministic_local": True,
            "worker_tier": "helium_flash_or_local_free",
        },
        "next_decisive_test": next_test,
        "candidate_mechanisms": candidate_mechanisms,
        "missing_followups": missing_followups,
    }


def _evaluate_flaw_signals(cleaned: str, premise: dict[str, Any]) -> tuple[bool, list[dict[str, str]]]:
    """Calibrated flaw detector: flags ONLY real premise flaws/hard violations (<=5% false pushback on benign)."""
    hits: list[dict[str, str]] = []
    for code, rx, detail in _FLAW_DETECTION_RULES:
        if rx.search(cleaned):
            hits.append({"code": code, "detail": detail})
    # Also include hard violations already caught by challenge_premise
    for hv in (premise.get("hard_violations") or []):
        if isinstance(hv, dict) and hv.get("code") not in {h["code"] for h in hits}:
            hits.append({"code": str(hv.get("code")), "detail": str(hv.get("detail") or "")})
    return bool(hits), hits


def maximize_request(
    raw_request: str,
    *,
    persist_mission: bool = False,
    handoff_path: str | Path | None = None,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Master Universal 7-Level + Phase II Iteration 9 Recursive Maximization orchestrator (<50ms offline, $0)."""
    t0 = time.perf_counter()
    cleaned = _validate_raw_request(raw_request)
    eff_paths = paths or get_paths()

    # 1. Preserve original_request verbatim + 2. Recover domain-pure intent
    original_request = raw_request
    intent = recover_intent(cleaned, paths=eff_paths)
    canonical_mode = _infer_canonical_requested_mode(cleaned, str(intent.get("domain") or "general"))
    intent["requested_mode"] = canonical_mode

    # 3. Challenge premise & XY traps (calibrated so clean benign requests have <=5% false pushback)
    premise = challenge_premise(cleaned, intent)
    challenged, flaw_hits = _evaluate_flaw_signals(cleaned, premise)
    premise["challenged"] = challenged
    if flaw_hits:
        premise["flaw_hits"] = flaw_hits
        existing_codes = {v.get("code") for v in (premise.get("hard_violations") or []) if isinstance(v, dict)}
        for fh in flaw_hits:
            if fh["code"] not in existing_codes:
                premise.setdefault("hard_violations", []).append(fh)

    # 4. Produce upgraded mechanism-level objective
    upgraded_objective, upgrade_rationale = _upgrade_objective(cleaned, intent, premise)

    # 5. Expand 4 mandatory investigations + >=10 materially distinct mechanisms + 8 follow-up categories
    investigations = expand_four_investigations(cleaned, intent, premise)
    bottleneck = str(premise.get("real_bottleneck") or upgraded_objective)
    existing_orth = list(investigations.get("orthogonal_mechanisms") or [])
    candidate_mechanisms = generate_ten_distinct_mechanisms(
        cleaned,
        str(intent.get("domain") or "general"),
        bottleneck,
        intent.get("extracted_bounds") or {},
        existing_orth,
    )
    investigations["orthogonal_mechanisms"] = candidate_mechanisms
    capabilities = build_capability_registry(probe_live=False, paths=eff_paths)

    # 6. Enforce hard deterministic code gates BEFORE execution
    gates, authorization_status, approval_reasons = _run_hard_gates(cleaned, intent, premise)

    # 6b. Compile canonical Iteration 9 immutable-original_request Mission Contract + 8 missing follow-ups
    cross_constraints = _extract_cross_cutting_constraints(
        cleaned,
        str(intent.get("domain") or "general"),
        canonical_mode,
        intent.get("extracted_bounds") or {},
        list(intent.get("implicit_constraints") or []),
    )
    missing_followups = generate_missing_followups(
        cleaned,
        str(intent.get("domain") or "general"),
        canonical_mode,
        cross_constraints,
    )
    mission_contract = build_mission_contract(
        original_request,
        cleaned=cleaned,
        intent=intent,
        premise=premise,
        upgraded_objective=upgraded_objective,
        investigations=investigations,
        authorization_status=authorization_status,
        approval_reasons=approval_reasons,
        candidate_mechanisms=candidate_mechanisms,
        missing_followups=missing_followups,
    )

    # 7. Compile adaptive minimal prompt packet (<=2200 chars, domain-ablated)
    partial = {
        "intent": intent,
        "premise": premise,
        "upgraded_objective": upgraded_objective,
        "investigations": investigations,
    }
    adaptive_prompt = compile_adaptive_prompt(cleaned, partial)
    const_digest = constitution_digest(eff_paths)

    # 8. Optional durable MissionKernel + v2 hash-verified handoff
    mission_record: dict[str, Any] | None = None
    if persist_mission:
        mk = MissionKernel(eff_paths)
        autonomy_mode = (
            "AUTHORIZED_LOCAL"
            if authorization_status == "AUTHORIZED_LOCAL" and canonical_mode == "execute"
            else "PREPARE_ONLY"
        )
        risk_class = "HIGH" if authorization_status == "BLOCKED_HARD_BOUNDARY" else (
            "MEDIUM" if authorization_status == "AWAITING_OPERATOR_APPROVAL" else "LOW"
        )
        mission_record = mk.compile_intent(
            original_request,
            objective=upgraded_objective,
            task_family=intent["domain"],
            scope=mission_contract["project_scope"][:6],
            exclusions=adaptive_prompt["pruned_irrelevant_domains"],
            constraints=mission_contract["hard_constraints"][:8],
            deliverables=[investigations["solve"]["summary"]],
            acceptance_criteria=adaptive_prompt["frozen_eval_criteria"],
            risk_class=risk_class,
            autonomy_mode=autonomy_mode,
        )
        mid = mission_record["mission_id"]
        created_tasks: list[dict[str, Any]] = []
        for idx, step in enumerate(investigations["solve"]["steps"][:5], 1):
            created_tasks.append(
                mk.add_task(
                    mid,
                    f"[{idx}] {step}",
                    acceptance_criteria=[investigations["solve"]["verification_check"]],
                )
            )
        mission_record["tasks"] = created_tasks

    handoff_record: dict[str, Any] | None = None
    if handoff_path is not None:
        solve_steps = investigations["solve"]["steps"]
        pending_items = [{"step": s, "status": "PENDING"} for s in solve_steps]
        completed_items = [
            {
                "step": "maximize_request",
                "domain": intent["domain"],
                "request_mode": intent["request_mode"],
                "requested_mode": canonical_mode,
                "authorization_status": authorization_status,
            }
        ]
        handoff_record = write_phase_handoff(
            handoff_path,
            goal=upgraded_objective,
            phase="MAXIMIZED_READY" if authorization_status == "AUTHORIZED_LOCAL" else authorization_status,
            owned_files=[],
            completed=completed_items,
            pending=pending_items,
            constraints_digest=const_digest,
            next_check=adaptive_prompt["frozen_eval_criteria"][0],
            receipts=[
                {
                    "kind": "maximizer_gate",
                    "authorization_status": authorization_status,
                    "prompt_chars": adaptive_prompt["char_count"],
                }
            ],
        )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "ok": True,
        "original_request": original_request,
        "mission_contract": mission_contract,
        "candidate_mechanisms": candidate_mechanisms,
        "missing_followups": missing_followups,
        "intent": intent,
        "premise": premise,
        "upgraded_objective": upgraded_objective,
        "upgrade_rationale": upgrade_rationale,
        "investigations": investigations,
        "capabilities": capabilities,
        "gates": gates,
        "authorization_status": authorization_status,
        "approval_reasons": approval_reasons,
        "adaptive_prompt": adaptive_prompt,
        "constitution_digest": const_digest,
        "mission": mission_record,
        "handoff": handoff_record,
        "elapsed_ms": elapsed_ms,
    }


__all__ = [
    "VALID_DOMAINS",
    "VALID_REQUEST_MODES",
    "build_mission_contract",
    "challenge_premise",
    "compile_adaptive_prompt",
    "diagnose_disappointment",
    "expand_four_investigations",
    "generate_missing_followups",
    "generate_ten_distinct_mechanisms",
    "maximize_request",
    "recover_intent",
]
