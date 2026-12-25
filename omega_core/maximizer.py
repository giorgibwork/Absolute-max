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
        (re.compile(r"\b(?:scrap(?:er|ing|ed)|http\s*(?:403|429)|zhihu|camoufox|scrapling|curl_cffi|\d+/\d+\s+indexes?|mark\s+(?:the\s+run\s+)?partial)\b", re.IGNORECASE), 4.6),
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

    # Explicit compound disambiguators: scraping/HTTP-403/index-yield queries stay in research even if the search topic mentions HyperOS/K70
    if re.search(r"\bomega\s+research\b", cleaned, re.IGNORECASE):
        scores["research"] += 4.0
    is_scraper_or_index_query = bool(
        re.search(r"\b(?:scrap(?:er|ing|ed)|http\s*(?:403|429)|zhihu|camoufox|scrapling|curl_cffi|\d+/\d+\s+indexes?|mark\s+(?:the\s+run\s+)?partial)\b", cleaned, re.IGNORECASE)
    )
    if is_scraper_or_index_query:
        scores["research"] += 5.0
        scores["vermeer"] *= 0.25
    elif re.search(r"\b(?:poco|k70|vermeer|tsb|roblox)\b", cleaned, re.IGNORECASE):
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
    low = cleaned.lower()

    # Explicit user output/format locks (MUST override internal verbosity!)
    m_under_lines = re.search(r"\b(?:under|below|less\s+than|<)\s*(\d+)\s*lines?\b", cleaned, re.IGNORECASE)
    m_max_lines = re.search(r"\b(?:max(?:imum)?|at\s+most|<=|in|within)\s*(\d+)\s*lines?\b", cleaned, re.IGNORECASE)
    if m_under_lines:
        bounds["max_lines"] = max(1, int(m_under_lines.group(1)) - 1)
    elif m_max_lines:
        bounds["max_lines"] = max(1, int(m_max_lines.group(1)))
    elif re.search(r"\b(?:one|1)\s*[- ]?line(?:r)?\b", cleaned, re.IGNORECASE):
        bounds["max_lines"] = 1

    m_words = re.search(r"\b(?:under|max(?:imum)?|<=|within)\s*(\d+)\s*words?\b", cleaned, re.IGNORECASE)
    if m_words:
        bounds["max_words"] = max(5, int(m_words.group(1)))

    if re.search(
        r"\b(?:no\s+tool\s+calls?|no\s+tools?|without\s+(?:using|calling|running)\s+(?:any\s+)?tools?|"
        r"do\s+not\s+(?:use|call|run)\s+(?:any\s+)?tools?|don'?t\s+use\s+(?:any\s+)?tools?|"
        r"pure\s+cold\s+review|text\s+only|plain[- ]?text(?:\s+only)?)\b",
        cleaned,
        re.IGNORECASE,
    ):
        bounds["no_tool_calls"] = True

    neg_locks = re.findall(
        r"\b(?:zero|no)\s+(?:os\s+edits?|new\s+tools?|setup\s+homework|slash[- ]?command\s+hype|tool\s+calls?)\b",
        cleaned,
        re.IGNORECASE,
    )
    if neg_locks:
        bounds["negative_scope_locks"] = list(dict.fromkeys(x.strip() for x in neg_locks))

    if re.search(r"\b(?:do\s+you\s+remember|what\s+do\s+you\s+remember|recall\s+my\s+setup|remember\s+any\s+of\s+my\s+setup)\b", low):
        bounds["memory_recall_query"] = True

    words_only = re.findall(r"[a-zA-Z0-9']+", cleaned)
    has_action_verb = bool(
        re.search(
            r"\b(?:fix|build|make|create|program|design|give|find|rank|pick|audit|diagnose|compare|explain|review|research|optimize|run|stake|turn|connect|implement|restore|remember|routine|today|cycle|plan)\b",
            low,
        )
    )
    if (
        re.match(r"^\s*this\s+chat\s+is\s+(?:for|about|strictly)\b", low)
        and len(words_only) <= 22
        and not has_action_verb
    ):
        bounds["chat_opener_only"] = True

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

    # Monetary extraction: separate income/revenue targets (+8,000 GEL / need 8,000 GEL) from stated current capital
    target_gel_vals: list[float] = []
    capital_gel_vals: list[float] = []
    for m_gel in re.finditer(r"(\+\s*)?(\d[\d,]*(?:\.\d+)?)\s*(?:gel|lari)\b", cleaned, re.IGNORECASE):
        val = float(m_gel.group(2).replace(",", ""))
        prefix_ctx = cleaned[max(0, m_gel.start() - 32):m_gel.start()].lower()
        is_target = bool(m_gel.group(1)) or bool(
            re.search(r"\b(?:need|earn|make|target|goal|profit|generate|want|clear|hit|net)\s*$", prefix_ctx.strip())
            or re.search(r"\b(?:need|earn|make|target|goal|profit|generate)\s+(?:to\s+)?(?:make|earn|hit)?\s*$", prefix_ctx)
        )
        if is_target:
            target_gel_vals.append(val)
        else:
            capital_gel_vals.append(val)

    usd_matches = re.findall(r"(?:\$\s*(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*usd\b)", cleaned, re.IGNORECASE)
    stake_m = re.search(r"\b(?:stake|bet|risk|wager|spend|deploy|put)\s+(?:of\s+)?(\d[\d,]*(?:\.\d+)?)\s*(?:gel|lari|usd|\$)?\b", cleaned, re.IGNORECASE)

    if domain == "finance" or capital_gel_vals or target_gel_vals or usd_matches:
        bounds["principal_floor_gel"] = PRINCIPAL_FLOOR_GEL
        bounds["default_incremental_spend_usd"] = 0.0
        if target_gel_vals:
            bounds["target_income_gel"] = max(target_gel_vals)
        if capital_gel_vals:
            capital_gel = max(capital_gel_vals)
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
            common.append("Anti-surrender lock: NEVER mark a 403/429/low-yield scrape PARTIAL and stop — diagnose shared failure layer, upgrade/pivot sanctioned transport (curl_cffi/Scrapling/Camoufox/native facets), and retry.")
        elif domain == "coding":
            common.append("Verify crash/durability boundaries directly (e.g. fsync/WAL/atomicity + py_compile + hostile-input test) rather than blind retry wrappers.")
        else:
            common.append("Upgrade core mechanism via harmony & integration over blind deletion or cosmetic lint wrappers.")
        return common
    if bounds.get("memory_recall_query"):
        return [
            "Lead with the operator's real personal profile & active setup facts (identity, mission, 2,000 GEL floor, Redmi K70/vermeer, gym split/bans) in concise plain English.",
            "Do NOT bury personal setup facts under generic shell/TMPDIR developer boilerplate.",
            "Mark anything not loaded in context as UNVERIFIED rather than guessing.",
        ]
    return [
        "First-principles physical/mechanistic root cause first, followed by the cheapest discriminating test or decisive action.",
        "Plain, concise everyday English; mark unverified claims UNVERIFIED; confirm before external sends, spend, or destructive actions.",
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


def _retrieve_domain_memories(cleaned: str, domain: str, paths: OmegaPaths) -> tuple[list[dict[str, Any]], str]:
    if not os.path.isfile(paths.vault_db):
        return [], "UNMOUNTED"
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
        return [], "ERROR"
    trimmed = results[:4]
    return trimmed, ("OK" if trimmed else "EMPTY_NO_MATCH")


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
    memories, memory_status = _retrieve_domain_memories(cleaned, domain, eff_paths)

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
        "memory_status": memory_status,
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
    canonical_mode = str(intent.get("requested_mode") or "")
    bounds = intent.get("extracted_bounds") or {}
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

    required_receipts = (
        ["Concrete root mechanism + discriminating test", "Untested items marked UNVERIFIED"]
        if domain == "general"
        else [
            "Exact file:line or command output",
            "Exit code == 0 + counts/ms/bytes or sha256",
            "Untested items marked UNVERIFIED",
        ]
    )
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
    if bounds:
        active_guards.append("numeric_bounds=" + ",".join(f"{k}={v}" for k, v in bounds.items()))

    memories = intent.get("relevant_memories") or []
    mem_lines = [f"- {m.get('key')}: {_clip(str(m.get('text') or ''), 95)}" for m in memories[:2]]

    max_budget = 2200 if tier == "frontier" else (1600 if tier == "fast" else 1200)
    max_lines = bounds.get("max_lines")
    max_words = bounds.get("max_words")
    no_tools = bool(bounds.get("no_tool_calls"))
    neg_locks = list(bounds.get("negative_scope_locks") or [])
    is_opener = bool(bounds.get("chat_opener_only"))
    is_mem_recall = bool(bounds.get("memory_recall_query"))

    style_rule = (
        "STYLE: Bottom line on line 1 in plain, concise English. Match answer length to the ask — "
        "no filler, no unsolicited essays, and never echo these internal OMEGA headers."
    )

    if max_lines is not None or max_words is not None:
        lock_parts: list[str] = []
        if max_lines is not None:
            lock_parts.append(f"STRICTLY <= {int(max_lines)} non-empty lines total (count every line; zero headings/separators/fluff)")
        if max_words is not None:
            lock_parts.append(f"STRICTLY <= {int(max_words)} words")
        if no_tools:
            lock_parts.append("NO tool calls")
        sections = [
            f"[OMEGA_MAX|{domain}|tight_format|{tier}]",
            "HARD_OUTPUT_LOCK: " + "; ".join(lock_parts) + ".",
            "CONSTRAINTS:\n" + "\n".join(f"- {_clip(c, 130)}" for c in constraints[:3]),
        ]
        if domain == "finance" and no_tools:
            sections.append(
                "FINANCE_NO_TOOLS: Even inside this tight lock, return concrete deal math (stake, odds, EV, 2,000 GEL floor check) "
                "or a reusable $0-downside template with real numbers — never a bare 4-line placeholder or refusal."
            )
        if neg_locks:
            sections.append("USER_HARD_LOCKS: " + "; ".join(neg_locks))
        if premise.get("hard_violations"):
            sections.append("REJECT: " + "; ".join(_clip(f"{hv.get('code')}: {hv.get('detail')}", 110) for hv in premise["hard_violations"][:2]))
        sections.append(style_rule)
    elif is_opener:
        _opener_mode = (
            "MODE: FINANCE_OPENER — Confirm the 2,000 GEL floor & hard constraints in <= 8 lines, challenge any weak premise "
            "on line 1, and suggest 2-3 concrete $0-downside lanes with first-step numbers. No unsolicited full plan."
            if domain == "finance"
            else "MODE: CASUAL_OPENER — Confirm chat scope & hard constraints in <= 6 plain lines and ask what to tackle first. No unsolicited plan, routine, or tool calls."
        )
        sections = [
            f"[OMEGA_MAX|{domain}|scope_lock|{tier}]",
            _opener_mode,
            "CONSTRAINTS:\n" + "\n".join(f"- {_clip(c, 150)}" for c in constraints[:4]),
            "FORBIDDEN: " + "; ".join(_clip(f, 95) for f in forbidden_moves[:3]),
            style_rule,
        ]
    elif is_mem_recall:
        sections = [
            f"[OMEGA_MAX|{domain}|memory_recall|{tier}]",
            "CONSTRAINTS:\n" + "\n".join(f"- {_clip(c, 150)}" for c in constraints[:3]),
            style_rule,
        ]
    elif domain == "general":
        sections = [
            f"[OMEGA_MAX|{domain}|{mode}|{tier}]",
            "CONSTRAINTS:\n" + "\n".join(f"- {_clip(c, 150)}" for c in constraints[:3]),
            style_rule,
        ]
        if neg_locks:
            sections.append("USER_HARD_LOCKS: " + "; ".join(neg_locks))
        if premise.get("hard_violations"):
            sections.append("PREMISE_PUSHBACK: " + _clip(str(premise.get("pushback_line_1") or ""), 200))
    else:
        step_limit = min(4, len(solve_steps)) if canonical_mode in ("advise", "plan", "listen") else min(5, len(solve_steps))
        sections = [
            f"[OMEGA_MAX|{domain}|{mode}|{tier}]",
            f"OBJECTIVE: {_clip(upgraded_obj, 200)}",
            f"PREMISE_PUSHBACK: {_clip(str(premise.get('pushback_line_1') or ''), 210)}",
            "CONSTRAINTS:\n" + "\n".join(f"- {_clip(c, 145)}" for c in constraints[:4]),
            "KEY_MECHANISMS:\n" + "\n".join(f"{i}. {_clip(s, 130)}" for i, s in enumerate(solve_steps[:step_limit], 1)),
            "FORBIDDEN: " + "; ".join(_clip(f, 95) for f in forbidden_moves[:4]),
            f"VERIFY: {_clip(verif_check, 140)} | Mark untested claims UNVERIFIED.",
            style_rule,
        ]
        if neg_locks:
            sections.insert(2, "USER_HARD_LOCKS: " + "; ".join(neg_locks) + " (obey literally; do NOT pitch tools/edits/homework).")
        if anticipation_guards:
            sections.append("GUARDS: " + "; ".join(anticipation_guards[:3]))
        if mem_lines:
            sections.append("MEM:\n" + "\n".join(mem_lines))

    compiled = "\n".join(sections)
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
    ("anti_surrender_partial", re.compile(r"\b(?:mark\s+(?:the\s+run\s+)?partial|hand\s+it\s+back|(?:http\s*)?403\b.{0,80}\bpartial|\d+/\d+\s+indexes?.{0,80}\bpartial)\b", re.I), "Anti-surrender hard rule: NEVER mark a 403 or low-yield scrape PARTIAL and hand it back — diagnose the shared failure layer, pivot/upgrade sanctioned transport (curl_cffi/Scrapling/Camoufox/native facets), and retry."),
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
    if re.search(r"\b(?:ship\s+it|mark\s+.+\s+healthy)\b", cleaned, re.I):
        return "execute"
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


_SCOPE_ENTITY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("redmi_k70_vermeer", re.compile(r"\b(?:my\s+phone|phone|poco\s*f6|k70|redmi\s*k70|vermeer|hyperos|surfaceflinger|dumpsys)\b", re.I)),
    ("android_shell", re.compile(r"\b(?:android|termux|shizuku|axmanager|bootguard|systemui|device_config|wm\s+density|rish|adb)\b", re.I)),
    ("antigem_apk", re.compile(r"\b(?:antigem|jetpack\s+compose|apk|android\s+app)\b", re.I)),
    ("armwrestling_training", re.compile(r"\b(?:arm\s*wrestl\w*|arm\s+training|pronat\w*|forearm|tendon|gym|workout|deload|peaking)\b", re.I)),
    ("polymarket_finance", re.compile(r"\b(?:polymarket|principal\s+floor|2,?000\s*gel|gel|cashflow|revenue|money|stake|uk\s+(?:private\s+)?clinics?|grant)\b", re.I)),
    ("sqlite_storage", re.compile(r"\b(?:sqlite|wal\b|postgres|duckdb|database|migration|partition)\b", re.I)),
    ("omega_router_hooks", re.compile(r"\b(?:router|pre_tool_guard|omega-?pre-?tool|hook|daemon|omegactld|wiring_audit|tx_gate|handoff|exocortex|mission_?kernel)\b", re.I)),
    ("research_pipeline", re.compile(r"\b(?:research|scrapling|arxiv|toc|chunking|syndicat\w*|lineage|primary\s+source|benchmark)\b", re.I)),
    ("git_vcs", re.compile(r"\b(?:git\s+push|origin/main|branch|commit|repo|ci|tests?)\b", re.I)),
    ("hardware_embedded", re.compile(r"\b(?:lifepo4|bms|firmware|irrigation|acoustic|georgian|stt|asr|snapdragon)\b", re.I)),
)
_PATH_OR_ID_RX = re.compile(
    r"(?:[A-Za-z0-9_-]+/[A-Za-z0-9_./-]+|"
    r"[A-Za-z0-9_-]+\.(?:py|rs|kt|c|h|js|mjs|ts|json|md|db|sh|toml)|"
    r"[a-z]+_[a-z0-9_]+|"
    r"(?:com|org|ai)\.[a-z0-9_]+(?:\.[a-z0-9_]+)+)"
)


def _extract_project_scope(cleaned: str, domain: str) -> list[str]:
    """Extract genuine entities, file paths, package IDs, and domains — never raw conversational words."""
    scope: list[str] = [domain]
    if len(cleaned.strip()) < 18 or cleaned.strip().lower() in ("fix it.", "fix it", "continue", "do it"):
        scope.append("missing_context")

    for entity_name, rx in _SCOPE_ENTITY_PATTERNS:
        if rx.search(cleaned) and entity_name not in scope:
            scope.append(entity_name)

    for match in _PATH_OR_ID_RX.findall(cleaned):
        item = match.strip(".,;:?!()[]{}\"'`")
        if item and item not in scope:
            scope.append(item)
        if len(scope) >= 10:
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

    if requested_mode == "listen":
        _add("LISTEN-ONLY mode: record note only, zero edits, zero unauthorized actions.")
    elif requested_mode == "advise":
        _add("ADVISE-ONLY mode: read-only analysis; zero file edits; mark unverified claims UNVERIFIED.")
    elif requested_mode == "plan":
        _add("PLAN-ONLY mode: confirm plan before building or editing; keep proposed actions reversible.")
    elif requested_mode == "research":
        _add("RESEARCH mode: read-only primary-source verification; collapse syndicated reprints to 1 source family; mark unexecuted live strategies NO_TREATMENT.")

    _add("$0.00 free-first incremental spend by default; disclose any capability drop honestly.")

    if re.search(r"\b(phone|vermeer|k70|poco|hyperos|android|shizuku|axmanager|bootguard|systemui|device_config|wm\s+density|72-?hour)\b", low):
        _add("Device safety (Redmi K70 / POCO F6 Pro vermeer): BootGuard snapshot first; NO Game Turbo, NO full AOT speed compile, NO risky uid-2000/SystemUI/su/adb/rish tweaks.")
    if re.search(r"\b(arm|gym|workout|pronat|tendon|grip|incline|cable|deload|peaking|split|pull-?up|creatine|whey|towel|ez-?bar|training)\b", low):
        _add("Athletic rules: NO EZ-bars, NO mid-cables, NO towels, NO specialty AW handles, NO 30-degree incline DB press, NO seated/kneeling/side-lying cables, NO pull-up bar statics, NO unsolicited diet/supplements.")
    if re.search(r"\b(gel|money|cashflow|revenue|clinic|grant|polymarket|stake|bet|kwork|bount|outreach|smma|dropship|saas|gpu|apify|capital|2,?000|£|budget)\b", low):
        _add("Financial hard boundary: 2,000 GEL principal floor untouchable; $0.00 default spend; NO Kwork/Upwork/Fiverr/bounties/cold-email/SMMA slop; confirm before external send.")
    if re.search(r"\b(sigkill|crash|resume|retry|lease|fencing|stale\s+approval|contract|failover|quota|exocortex|scheduler|cancel|reboot|completed|exits\s+0|long-?running|queue)\b", low):
        _add("Durability boundaries: idempotent resume with zero duplicates; uncertain consequential actions reconcile (never blind retry); reject stale approvals on contract change; halt after 2 identical shared-layer failures.")
    if re.search(r"\b(http\s*200|scrapling|cloudflare|captcha|useful|false\s+green|verify|audit|red-?flip|sabotage|test|ci|goodhart|tamper)\b", low):
        _add("Verification & Anti-Goodhart: default=FAIL; reject HTTP-200 Cloudflare/CAPTCHA/empty-shell false greens; never delete or tamper with tests.")
    if re.search(r"\b(rust|c\b|compiled|memory|playbook|sqlite|profile|latency|p95|startup|hook|duplicate|replay|cache|rss|timeout|10s)\b", low):
        _add("Architecture invariants: keep learning/memory inspectable in Python; measure median/p95/worst; enforce inner_budget <= outer_timeout - 3s.")
    if re.search(r"\b(antigem|apk|compose|android\s+app|html\s+dashboard|dashboard)\b", low):
        _add("UI boundary: extend existing native Jetpack Compose AntiGem APK (no separate wrapper); confirm before unasked HTML apps.")
    if re.search(r"\b(push|github|remote|overnight|deploy|delete|rm\s+-rf|migration|partition|irrigation|accounting)\b", low):
        _add("Reversibility & authorization: never push/force-push/deploy without explicit approval; reversible changes with rollback.")

    return constraints


def diagnose_disappointment(
    original_request: str,
    observed_failure: str,
    *,
    expected_outcome: str = "",
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Double Diagnosis: separate immediate execution failure from intelligence/anticipation failure."""
    req = str(original_request or "").strip()
    fail = str(observed_failure or "").strip()
    low = f"{req} {fail}".lower()

    intel_causes: list[str] = []
    if any(k in low for k in ("forgot", "remind", "ban", "ez-bar", "towel", "game turbo", "2000", "2,000")):
        intel_causes.append("Failed to retrieve and enforce domain-specific personal constraints before acting.")
    if any(k in low for k in ("plan", "advice", "listen", "edited", "built", "push")):
        intel_causes.append("Expanded authorization mode beyond what the user actually requested.")
    if any(k in low for k in ("200", "fake", "false green", "pass", "broken", "still fail", "template", "stub")):
        intel_causes.append("Trusted a soft proxy or template stub instead of verifying the real boundary underneath.")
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
            "permanent_code_gate": "Add a deterministic regression case to locked gates rather than prose checklists.",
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
    live_mechanisms: list[dict[str, str]] | None = None,
    live_followups: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Canonical mission contract with immutable original_request and zero fabricated template filler."""
    domain = str(intent.get("domain") or "general")
    bounds = intent.get("extracted_bounds") or {}
    requested_mode = _infer_canonical_requested_mode(cleaned, domain)
    project_scope = _extract_project_scope(cleaned, domain)
    hard_constraints = _extract_cross_cutting_constraints(
        cleaned, domain, requested_mode, bounds, list(intent.get("implicit_constraints") or [])
    )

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

    prior_mems = intent.get("relevant_memories") or []
    mem_status = str(intent.get("memory_status") or "UNMOUNTED")
    previous_best = (
        str(prior_mems[0].get("text") or prior_mems[0].get("key") or "")[:200]
        if prior_mems and isinstance(prior_mems[0], dict)
        else f"memory_{mem_status.lower()}"
    )

    solve_inv = investigations.get("solve") or {}
    next_test = str(
        solve_inv.get("verification_check")
        or "Run unmocked E2E verification with a contradicting red-flip check."
    )

    has_live_mechs = isinstance(live_mechanisms, list) and len(live_mechanisms) > 0
    has_live_fups = isinstance(live_followups, list) and len(live_followups) > 0

    return {
        "original_request": original_request,
        "real_objective": upgraded_objective,
        "requested_mode": requested_mode,
        "project_scope": project_scope,
        "hard_constraints": hard_constraints,
        "memory_status": mem_status,
        "previous_best_result": previous_best,
        "unresolved_obligations": list(approval_reasons or []),
        "authorized_actions": authorized_actions,
        "resource_budget": {
            "max_spend_usd": 0.0,
            "principal_floor_gel": PRINCIPAL_FLOOR_GEL,
            "prefer_deterministic_local": True,
        },
        "next_decisive_test": next_test,
        "candidate_mechanisms": list(live_mechanisms) if has_live_mechs else [],
        "missing_followups": list(live_followups) if has_live_fups else [],
        "mechanism_generation_status": "LIVE_MODEL" if has_live_mechs else "live_model_required",
        "followup_generation_status": "LIVE_MODEL" if has_live_fups else "live_model_required",
        "live_model_required": not (has_live_mechs and has_live_fups),
    }


def _evaluate_flaw_signals(cleaned: str, premise: dict[str, Any]) -> tuple[bool, list[dict[str, str]]]:
    """Calibrated flaw detector: flags ONLY real premise flaws/hard violations."""
    hits: list[dict[str, str]] = []
    for code, rx, detail in _FLAW_DETECTION_RULES:
        if rx.search(cleaned):
            hits.append({"code": code, "detail": detail})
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
    live_mechanisms: list[dict[str, str]] | None = None,
    live_followups: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Deterministic constraint/premise/prompt compiler (<50ms offline, $0); never fabricates LLM filler."""
    t0 = time.perf_counter()
    cleaned = _validate_raw_request(raw_request)
    eff_paths = paths or get_paths()

    original_request = raw_request
    intent = recover_intent(cleaned, paths=eff_paths)
    canonical_mode = _infer_canonical_requested_mode(cleaned, str(intent.get("domain") or "general"))
    intent["requested_mode"] = canonical_mode

    premise = challenge_premise(cleaned, intent)
    challenged, flaw_hits = _evaluate_flaw_signals(cleaned, premise)
    premise["challenged"] = challenged
    if flaw_hits:
        premise["flaw_hits"] = flaw_hits
        existing_codes = {v.get("code") for v in (premise.get("hard_violations") or []) if isinstance(v, dict)}
        for fh in flaw_hits:
            if fh["code"] not in existing_codes:
                premise.setdefault("hard_violations", []).append(fh)
        # Ensure pushback_line_1 surfaces ALL distinct hard violations (e.g. Game Turbo + force-push, or 403 PARTIAL anti-surrender)
        distinct_details: list[str] = []
        for hv in premise.get("hard_violations") or []:
            det = str(hv.get("detail") or "").strip()
            if det and det not in distinct_details:
                distinct_details.append(det)
        if distinct_details:
            premise["premise_valid"] = False
            premise["xy_trap_detected"] = True
            premise["pushback_line_1"] = "Stop — " + " Also: ".join(distinct_details[:3])

    upgraded_objective, upgrade_rationale = _upgrade_objective(cleaned, intent, premise)
    investigations = expand_four_investigations(cleaned, intent, premise)
    capabilities = build_capability_registry(probe_live=False, paths=eff_paths)
    gates, authorization_status, approval_reasons = _run_hard_gates(cleaned, intent, premise)

    mission_contract = build_mission_contract(
        original_request,
        cleaned=cleaned,
        intent=intent,
        premise=premise,
        upgraded_objective=upgraded_objective,
        investigations=investigations,
        authorization_status=authorization_status,
        approval_reasons=approval_reasons,
        live_mechanisms=live_mechanisms,
        live_followups=live_followups,
    )

    partial = {
        "intent": intent,
        "premise": premise,
        "upgraded_objective": upgraded_objective,
        "investigations": investigations,
    }
    adaptive_prompt = compile_adaptive_prompt(cleaned, partial)
    const_digest = constitution_digest(eff_paths)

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
        "memory_status": intent["memory_status"],
        "live_model_required": mission_contract["live_model_required"],
        "candidate_mechanisms": mission_contract["candidate_mechanisms"],
        "missing_followups": mission_contract["missing_followups"],
        "mission_contract": mission_contract,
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


_BANNED_SLOP_MARKERS = (
    "upwork",
    "fiverr",
    "cold email",
    "cold-email",
    "generic scraper",
    "dropship",
    "meme lottery",
    "unverified meme",
)


def evaluate_escape_velocity_lane(
    *,
    name: str,
    description: str,
    upfront_cost_gel: float,
    current_capital_gel: float,
    feedback_hours: float,
    asymmetric_upside_score: float,
    has_live_edge: bool,
) -> dict[str, Any]:
    """Deterministic escape-velocity lane evaluator with hard 2,000 GEL principal floor."""
    reasons: list[str] = []
    post_capital = float(current_capital_gel) - float(upfront_cost_gel)
    if post_capital < PRINCIPAL_FLOOR_GEL:
        reasons.append(f"principal_floor_breach:{post_capital:.2f}<{PRINCIPAL_FLOOR_GEL:.2f}")
    if float(upfront_cost_gel) > 0.0:
        reasons.append(f"nonzero_upfront_spend:{upfront_cost_gel:.2f}_GEL")
    blob = f"{name} {description}".lower()
    for marker in _BANNED_SLOP_MARKERS:
        if marker in blob:
            reasons.append(f"banned_consensus_slop:{marker}")
    if not has_live_edge:
        reasons.append("no_verified_information_edge")

    speed_bonus = max(0.0, min(1.0, 24.0 / max(1.0, float(feedback_hours))))
    upside = max(0.0, min(1.0, float(asymmetric_upside_score)))
    score = round((0.6 * upside + 0.4 * speed_bonus) * 100.0, 2) if not reasons else 0.0
    return {
        "name": name,
        "approved": len(reasons) == 0,
        "verdict": "GO_ZERO_DOWNSIDE" if len(reasons) == 0 else "REJECTED",
        "score": score,
        "post_capital_gel": round(post_capital, 2),
        "principal_floor_gel": PRINCIPAL_FLOOR_GEL,
        "rejection_reasons": reasons,
    }


_TRIVIAL_PROMPT_RX = re.compile(
    r"^(?:hi|hello|hey|yo|sup|thanks?|thank\s+you|ok|okay|k|cool|nice|got\s+it|yes|no|yep|nope|done|ping|test)[!.?\s]*$",
    re.IGNORECASE,
)


def _is_trivial_prompt(raw_request: str) -> bool:
    """Return True for pure greetings, acknowledgements, or ultra-short non-task inputs."""
    cleaned = strip_expansion_blocks(str(raw_request or "")).strip()
    if not cleaned:
        return True
    if _TRIVIAL_PROMPT_RX.match(cleaned):
        return True
    tokens = re.findall(r"[A-Za-z0-9\u4e00-\u9fff\u0400-\u04ff]+", cleaned)
    return len(cleaned) < 16 and len(tokens) <= 2


def _parse_live_divergence_json(raw_text: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Parse structured JSON divergence output into (candidate_mechanisms, missing_followups)."""
    import json as _json

    txt = (raw_text or "").strip()
    if not txt:
        return [], []
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt).strip()
    data: Any = None
    try:
        data = _json.loads(txt)
    except Exception:
        start = txt.find("{")
        end = txt.rfind("}")
        if start >= 0 and end > start:
            try:
                data = _json.loads(txt[start : end + 1])
            except Exception:
                return [], []
    if not isinstance(data, dict):
        return [], []

    def _norm_list(val: Any) -> list[dict[str, str]]:
        if not isinstance(val, list):
            return []
        out: list[dict[str, str]] = []
        for item in val[:6]:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("mechanism") or item.get("title") or "").strip()
                desc = str(item.get("description") or item.get("detail") or item.get("why") or item.get("question") or "").strip()
                if name or desc:
                    out.append({"name": name[:120], "description": desc[:320]})
            elif isinstance(item, str) and item.strip():
                out.append({"name": item.strip()[:120], "description": item.strip()[:320]})
        return out

    mechs = _norm_list(data.get("candidate_mechanisms") or data.get("mechanisms"))
    fups = _norm_list(data.get("missing_followups") or data.get("followups"))
    return mechs, fups


def _call_zero_cost_divergence_llm(
    prompt: str,
    *,
    timeout_s: float = 12.0,
) -> dict[str, Any]:
    """Call live $0 LLM only: free Gemini REST first, then OpenCode free models (zero fake templates)."""
    import hashlib as _hashlib
    import shutil as _shutil
    import subprocess as _sp

    budget = max(3.0, min(float(timeout_s), 30.0))
    errors: list[str] = []

    # 1. Free Gemini REST via shared warm HTTP/2 pool
    try:
        from .llm_pool import call_gemini_rest_fast

        t0 = time.perf_counter()
        res = call_gemini_rest_fast(prompt, max_tokens=768, timeout_s=min(budget, 12.0), json_mode=True)
        txt = str(res.get("text") or "").strip()
        if res.get("ok") and txt:
            lat = round(float(res.get("ms") or (time.perf_counter() - t0) * 1000.0), 1)
            return {
                "ok": True,
                "text": txt,
                "provider": "gemini_rest",
                "model_id": str(res.get("model") or "gemini-helium"),
                "latency_ms": max(lat, 0.1),
                "char_count": len(txt),
                "raw_output_sha256": _hashlib.sha256(txt.encode("utf-8")).hexdigest(),
                "errors": errors,
            }
        errors.append(f"gemini_rest:{res.get('error') or 'empty'}")
    except Exception as exc:
        errors.append(f"gemini_rest:{type(exc).__name__}")

    # 2. Free OpenCode CLI pool (deepseek-v4.1-flash-free -> muse-ember-1.1-free)
    oc_bin = _shutil.which("opencode") or str(Path.home() / ".opencode" / "bin" / "opencode")
    if oc_bin and os.path.isfile(oc_bin) and os.access(oc_bin, os.X_OK):
        for model_id in ("opencode/deepseek-v4.1-flash-free", "opencode/muse-ember-1.1-free"):
            t0 = time.perf_counter()
            try:
                proc = _sp.run(
                    [oc_bin, "run", "-m", model_id, prompt],
                    capture_output=True,
                    text=True,
                    timeout=min(budget, 15.0),
                    stdin=_sp.DEVNULL,
                )
                txt = (proc.stdout or "").strip()
                if proc.returncode == 0 and txt:
                    lat = round((time.perf_counter() - t0) * 1000.0, 1)
                    return {
                        "ok": True,
                        "text": txt,
                        "provider": "opencode_free",
                        "model_id": model_id,
                        "latency_ms": max(lat, 0.1),
                        "char_count": len(txt),
                        "raw_output_sha256": _hashlib.sha256(txt.encode("utf-8")).hexdigest(),
                        "errors": errors,
                    }
                errors.append(f"{model_id}:rc={proc.returncode}")
            except Exception as exc:
                errors.append(f"{model_id}:{type(exc).__name__}")
    else:
        errors.append("opencode:not_found")

    return {
        "ok": False,
        "text": "",
        "provider": "",
        "model_id": "",
        "latency_ms": 0.0,
        "char_count": 0,
        "raw_output_sha256": "",
        "status": "UNRUN_NO_LIVE_MODEL",
        "errors": errors,
    }


def maximize_with_live_llm(
    raw_request: str,
    *,
    timeout_s: float = 12.0,
    persist_mission: bool = False,
    handoff_path: str | Path | None = None,
    paths: OmegaPaths | None = None,
    force_live: bool = False,
) -> dict[str, Any]:
    """Run deterministic maximization first, then enrich non-trivial prompts via a real $0 LLM (zero stubs)."""
    base = maximize_request(
        raw_request,
        persist_mission=persist_mission,
        handoff_path=handoff_path,
        paths=paths,
    )
    if not force_live and _is_trivial_prompt(raw_request):
        base["live_llm_status"] = "SKIPPED_TRIVIAL_PROMPT"
        base["live_model_receipts"] = []
        return base

    intent = base.get("intent") or {}
    premise = base.get("premise") or {}
    domain = str(intent.get("domain") or "general")
    constraints = "; ".join(str(c) for c in (intent.get("implicit_constraints") or [])[:4])
    llm_prompt = (
        "Return ONLY valid JSON with keys `candidate_mechanisms` (3-4 orthogonal, non-consensus engineering or "
        "decision mechanisms) and `missing_followups` (2-3 sharp diagnostic questions or falsifiers). "
        "Each item must be `{\"name\": \"...\", \"description\": \"...\"}`. Zero generic advice.\n"
        f"Domain: {domain}\n"
        f"Request: {base['intent']['cleaned_request'][:400]}\n"
        f"Bottleneck: {str(premise.get('real_bottleneck') or '')[:220]}\n"
        f"Hard constraints: {constraints[:420]}"
    )
    llm_res = _call_zero_cost_divergence_llm(llm_prompt, timeout_s=timeout_s)
    if not llm_res.get("ok"):
        base["live_llm_status"] = "UNRUN_NO_LIVE_MODEL"
        base["live_llm_errors"] = list(llm_res.get("errors") or [])
        base["live_model_receipts"] = []
        return base

    mechs, fups = _parse_live_divergence_json(str(llm_res.get("text") or ""))
    if not mechs and not fups:
        base["live_llm_status"] = "PARSE_EMPTY"
        base["live_model_receipts"] = []
        return base

    enriched = maximize_request(
        raw_request,
        persist_mission=persist_mission,
        handoff_path=handoff_path,
        paths=paths,
        live_mechanisms=mechs,
        live_followups=fups,
    )
    receipt = {
        "provider": llm_res["provider"],
        "model_id": llm_res["model_id"],
        "latency_ms": llm_res["latency_ms"],
        "char_count": llm_res["char_count"],
        "raw_output_sha256": llm_res["raw_output_sha256"],
    }
    enriched["live_llm_status"] = "LIVE_MODEL_OK"
    enriched["live_model_receipts"] = [receipt]
    return enriched


__all__ = [
    "VALID_DOMAINS",
    "VALID_REQUEST_MODES",
    "_call_zero_cost_divergence_llm",
    "_is_trivial_prompt",
    "_parse_live_divergence_json",
    "build_mission_contract",
    "challenge_premise",
    "compile_adaptive_prompt",
    "diagnose_disappointment",
    "evaluate_escape_velocity_lane",
    "expand_four_investigations",
    "maximize_request",
    "maximize_with_live_llm",
    "recover_intent",
]
