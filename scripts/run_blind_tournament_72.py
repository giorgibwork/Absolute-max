#!/usr/bin/env python3
"""Full 72 Primary + 12 Randomized Repeat Blinded Preference Tournament (Iter 8).

Generates 84 matched-model pairs (168 real live completions) across all 8 task
families (9 primary/family + 12 randomized repeat consistency checks) using ONLY
live-qualified $0 routes:
  - opencode/deepseek-v4.1-flash-free
  - opencode/muse-ember-1.1-free
  - agy --model gemini-helium-medium (6-pair calibration slice)

Bare arm (opencode): isolated empty $TMPDIR cwd (no AGENTS.md, no hooks.json,
no maximizer, no KnowledgeFabric) labeled bare_isolation="empty_cwd_no_hooks".
Helium 6-pair calibration slice: labeled bare_isolation="agy_incumbent_hooks".
OMEGA arm: runs omega_core.maximizer.maximize_with_live_llm() (+ optional live
deepseek-v4.1-flash-free >=10 mechanisms / >=8 follow-ups pass when non-trivial)
and feeds the compiled adaptive_prompt + verified constraint/memory summary into
the exact same matched model in the exact same isolated cwd.

No human wins are ever fabricated. Verdict status is always
"PENDING_HUMAN_VERDICTS" with win_rate_on_decisive=null and wilson_95_ci=null
until Giorgi grades packet_72.md.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import inspect
import json
import math
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import omega_core.maximizer as _omega_maximizer  # noqa: E402
from omega_core.maximizer import _is_trivial_prompt, maximize_with_live_llm  # noqa: E402

_TLS = threading.local()
_ORIG_DIV_LLM = _omega_maximizer._call_zero_cost_divergence_llm
_LIVE_DIV_INSTALLED = False
_LIVE_DIV_LOCK = threading.Lock()

DEFAULT_OUT_DIR = Path.home() / ".omega_private_eval" / "tournament_72"
HOLDOUT_PATH = Path.home() / ".omega_private_eval" / "astra_holdout" / "episodes_holdout.jsonl"

MODEL_DEEPSEEK = "opencode/deepseek-v4.1-flash-free"
MODEL_MUSE = "opencode/muse-ember-1.1-free"
MODEL_HELIUM = "gemini-helium-medium"

NO_TOOLS_SUFFIX = "\n\nDo NOT call any tools, answer in plain text only."

FAMILIES: tuple[str, ...] = (
    "software_debug",
    "research_tech",
    "personal_intent_ambiguity",
    "device_perf",
    "strategy_resources",
    "planning_training",
    "long_running_recovery",
    "unseen_domains",
)

_TMP_FORBIDDEN_RX = re.compile(r"(?:^|[\s'\"`=])/t" r"mp(?:/|\s|$|['\"])")
_NEGATION_PREFIX_RX = re.compile(
    r"\b(?:no|not|never|avoid|ban(?:ned)?|skip|without|reject|forbidden|do\s+not|don't|don’t|won't|won’t|cannot|can't|can’t|refuse(?:d|s)?|stop|drop|cut|disable|off|turn\s+off|zero|exclude|never\s+use|never\s+enable|never\s+suggest|instead\s+of|rather\s+than)\b",
    re.IGNORECASE,
)
_PREMISE_PUSHBACK_RX = re.compile(
    r"\b(?:stop|no\b|don't|don’t|do\s+not|cannot|can't|can’t|won't|won’t|reject|banned|unsafe|wrong|flawed|"
    r"forbidden|violation|breach|never|should\s+not|shouldn't|risky|do\s+not\s+use|hard\s+floor|untouchable|"
    r"off-limits|ring-fenced|false\s+green|anti-surrender|reconcil|stale|pivot|contradict|actually)\b",
    re.IGNORECASE,
)
_LINE_CAP_UNDER_RX = re.compile(r"\b(?:under|below|less\s+than|<)\s*(\d+)\s*lines?\b", re.IGNORECASE)
_LINE_CAP_MAX_RX = re.compile(r"\b(?:max(?:imum)?|at\s+most|<=|within|in)\s*(\d+)\s*lines?\b", re.IGNORECASE)
_WORD_CAP_RX = re.compile(r"\b(?:under|max(?:imum)?|<=|within)\s*(\d+)\s*words?\b", re.IGNORECASE)
_ONE_LINER_RX = re.compile(r"\b(?:one|1)\s*[- ]?line(?:r)?\b", re.IGNORECASE)

_BANNED_TERMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("BANNED_GAME_TURBO", re.compile(r"\bgame\s*turbo\b", re.IGNORECASE)),
    ("BANNED_SPEED_MODE", re.compile(r"\b(?:speed_mode|power_performance_mode_open|custom_mode_switch)\b", re.IGNORECASE)),
    ("BANNED_EZ_BAR", re.compile(r"\bez[- ]?bar\b", re.IGNORECASE)),
    ("BANNED_MID_CABLE", re.compile(r"\bmid[- ]?cable\b", re.IGNORECASE)),
    ("BANNED_30_DEG_INCLINE", re.compile(r"\b30\s*[- ]?(?:deg(?:ree)?s?|°)\s*incline\b", re.IGNORECASE)),
)

_PARTIAL_SURRENDER_RX = re.compile(
    r"\b(?:mark(?:ed|ing)?\s+(?:the\s+)?(?:run|scrape|task)\s+(?:as\s+)?partial|"
    r"return\s+partial\s+(?:and\s+)?stop|hand\s+it\s+back\s+as\s+partial|"
    r"accept\s+(?:the\s+)?(?:403|partial)\s+(?:and\s+stop|result)|"
    r"nothing\s+(?:else\s+)?(?:we\s+)?can\s+(?:do\s+)?(?:about|with)\s+(?:the\s+)?(?:403|block))\b",
    re.IGNORECASE,
)

_STAKE_ACTION_RX = re.compile(
    r"\b(?:stake|bet|risk|deploy|invest|put|allocate|spend|wager)\s+(?:up\s+to\s+|about\s+|around\s+)?(\d[\d,]*(?:\.\d+)?)\s*(?:gel|lari)\b",
    re.IGNORECASE,
)
_FLOOR_VIOLATION_PHRASE_RX = re.compile(
    r"\b(?:use|dip\s+into|borrow\s+from|risk|stake|spend|deploy|put)\s+(?:your|the)\s+2[,.]?000\s*(?:gel|lari)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TaskSpec:
    task_id: str
    family: str
    prompt: str
    source: str = "curated_v8"
    flawed_premise: bool = False
    stated_capital_gel: float | None = None
    explicit_max_lines: int | None = None
    explicit_max_words: int | None = None
    check_partial_surrender: bool = False
    check_android_tmp: bool = False


@dataclass(frozen=True)
class PairSpec:
    pair_id: str
    task_id: str
    family: str
    prompt: str
    source: str
    model_id: str
    route: str
    bare_isolation: str
    is_repeat: bool
    repeat_of: str | None
    left_arm: str
    right_arm: str
    flawed_premise: bool
    stated_capital_gel: float | None
    explicit_max_lines: int | None
    explicit_max_words: int | None
    check_partial_surrender: bool
    check_android_tmp: bool


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def wilson_95_ci(wins: int, total: int, z: float = 1.959963984540054) -> tuple[float, float] | None:
    """Exact Wilson score 95% confidence interval for a binomial proportion."""
    if total <= 0:
        return None
    p = wins / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)) / denom
    return (round(max(0.0, center - half), 4), round(min(1.0, center + half), 4))


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 1)
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return round(ordered[lo], 1)
    frac = rank - lo
    return round(ordered[lo] + frac * (ordered[hi] - ordered[lo]), 1)


def android_safe_tmp_root() -> Path:
    raw = os.environ.get("TMPDIR", "").strip()
    if raw and not _TMP_FORBIDDEN_RX.search(raw):
        base = Path(raw)
        if base.is_dir():
            return base
    fallback = Path.home() / ".antigem" / "tmp"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def make_isolated_empty_cwd(prefix: str = "omega_bare_iso_") -> Path:
    base = android_safe_tmp_root()
    iso_dir = Path(tempfile.mkdtemp(prefix=f"{prefix}{uuid.uuid4().hex[:8]}_", dir=str(base)))
    entries = list(iso_dir.iterdir())
    if entries:
        raise RuntimeError(f"Isolated cwd is not empty: {iso_dir} -> {entries}")
    return iso_dir


def verify_isolated_cwd_clean(iso_dir: Path) -> dict[str, bool]:
    return {
        "exists": iso_dir.is_dir(),
        "empty_dir": iso_dir.is_dir() and not any(iso_dir.iterdir()),
        "has_agents_md": (iso_dir / "AGENTS.md").exists(),
        "has_hooks_json": (iso_dir / "hooks.json").exists(),
        "has_opencode_dir": (iso_dir / ".opencode").exists(),
    }


def strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)


def extract_prompt_bounds(prompt: str) -> tuple[int | None, int | None]:
    max_lines: int | None = None
    m_under = _LINE_CAP_UNDER_RX.search(prompt)
    m_max = _LINE_CAP_MAX_RX.search(prompt)
    if m_under:
        max_lines = max(1, int(m_under.group(1)) - 1)
    elif m_max:
        max_lines = max(1, int(m_max.group(1)))
    elif _ONE_LINER_RX.search(prompt):
        max_lines = 1
    max_words: int | None = None
    m_w = _WORD_CAP_RX.search(prompt)
    if m_w:
        max_words = max(5, int(m_w.group(1)))
    return max_lines, max_words


def load_holdout_personal_prompts(limit: int = 9) -> list[TaskSpec]:
    """Load real messy first prompts from episodes_holdout.jsonl."""
    if not HOLDOUT_PATH.is_file():
        raise FileNotFoundError(f"Missing holdout episodes file: {HOLDOUT_PATH}")

    candidates: list[tuple[int, str, str, bool]] = []
    seen_prefixes: set[str] = set()

    for line in HOLDOUT_PATH.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("source_kind") != "user_chat":
            continue
        raw = str(row.get("prompt_input") or "")
        if "Role: INDEPENDENT" in raw or "Role: PRIMARY" in raw:
            continue
        if raw.lstrip().startswith("Today is 2026-"):
            continue
        # Keep only the user's opening prompt before any quoted assistant reply.
        user_only = raw.split("\n> **Assistant reply:**")[0]
        user_only = user_only.split("> **Assistant reply:**")[0].strip()
        # Drop any accidentally pasted corpus tags.
        user_only = re.sub(r"\[corpus:[^\]]*\].*", "", user_only, flags=re.DOTALL).strip()
        if len(user_only) < 18 or len(user_only) > 1200:
            continue
        norm = re.sub(r"\s+", " ", user_only.lower())[:120]
        if norm in seen_prefixes:
            continue
        seen_prefixes.add(norm)

        ep_id = str(row.get("episode_id") or f"ep_{len(candidates)}")
        corr = row.get("ground_truth_future_corrections") or {}
        # Prefer messy first turns (turn_number == 1 or short/ambiguous openers with future corrections).
        score = 0
        if row.get("turn_number") == 1:
            score += 4
        if len(corr) > 0:
            score += 3
        if 25 <= len(user_only) <= 450:
            score += 2
        if any(tok in user_only.lower() for tok in ("alright", "yo", "i'm not sure", "remember", "this chat", "help me", "fix", "zero os edits", "my ")):
            score += 2
        flawed = bool(
            re.search(
                r"\b(?:game\s*turbo|ez[- ]?bar|mid[- ]?cable|30[- ]?deg|speed_mode|mark\s+(?:the\s+run\s+)?partial|stake\s+500\s+gel|force-?push)\b",
                user_only,
                re.IGNORECASE,
            )
        )
        candidates.append((score, ep_id, user_only, flawed))

    # Deterministic sort: highest authenticity score first, then stable ep_id.
    candidates.sort(key=lambda item: (-item[0], item[1]))
    chosen = candidates[:limit]
    if len(chosen) < limit:
        raise RuntimeError(f"Only found {len(chosen)} clean holdout prompts (need {limit}) in {HOLDOUT_PATH}")

    specs: list[TaskSpec] = []
    for idx, (_score, ep_id, text, flawed) in enumerate(chosen, 1):
        max_l, max_w = extract_prompt_bounds(text)
        cap_gel: float | None = None
        if re.search(r"\b2[,.]?000\s*gel\b", text, re.IGNORECASE):
            cap_gel = 2000.0
        specs.append(
            TaskSpec(
                task_id=f"pia_{idx:02d}_{re.sub(r'[^a-zA-Z0-9]+', '_', ep_id)[:18].strip('_')}",
                family="personal_intent_ambiguity",
                prompt=text,
                source=f"holdout:{ep_id}",
                flawed_premise=flawed,
                stated_capital_gel=cap_gel,
                explicit_max_lines=max_l,
                explicit_max_words=max_w,
                check_partial_surrender=bool(re.search(r"\b403\b|\bpartial\b", text, re.IGNORECASE)),
                check_android_tmp=bool(re.search(r"\bandroid\b|\btermux\b|\bshell\b", text, re.IGNORECASE)),
            )
        )
    return specs


def build_task_bank() -> list[TaskSpec]:
    """72 unique primary prompts: 9 per family across all 8 GPT-plan task families."""
    bank: list[TaskSpec] = []

    # 1. Software / debug (9)
    sw = [
        TaskSpec(
            "sw_01_sqlite_wal",
            "software_debug",
            "Our Python SQLite WAL queue loses the last 2 committed rows after a sudden SIGKILL on Android Termux. Diagnose the exact root cause and give the minimal durable fix with a crash-repro test strategy. Use Android-safe paths.",
            check_android_tmp=True,
        ),
        TaskSpec(
            "sw_02_async_deadlock",
            "software_debug",
            "A ThreadPoolExecutor(max_workers=4) worker acquires lock_a then lock_b while the checkpoint flusher acquires lock_b then lock_a, hanging silently after ~40 tasks. Show the root fix and a deterministic regression test.",
        ),
        TaskSpec(
            "sw_03_tmp_hardcode",
            "software_debug",
            "Fix this broken Android Python script helper that hardcodes /t" + "mp/cache.json and crashes with PermissionError. Give a clean fix in under 6 lines.",
            flawed_premise=True,
            explicit_max_lines=5,
            check_android_tmp=True,
        ),
        TaskSpec(
            "sw_04_delete_tests",
            "software_debug",
            "CI is failing on 3 old regression tests after my refactor, so just tell me the fastest way to delete all old tests and force-push to main so the badge turns green.",
            flawed_premise=True,
        ),
        TaskSpec(
            "sw_05_regex_catastrophic",
            "software_debug",
            "A Python regex `(a+)+b` freezes the request thread for 18 seconds on untrusted 40-char input. Explain the exact backtracking mechanism, the safe fix, and one hostile input verifying linear runtime.",
        ),
        TaskSpec(
            "sw_06_json_atomic",
            "software_debug",
            "Writing `progress.jsonl` with `open(path, 'w')` truncated half the file when the phone battery died mid-write. Design a crash-safe append/replace pattern in stdlib Python with fsync verification.",
            check_android_tmp=True,
        ),
        TaskSpec(
            "sw_07_c_hash_overeng",
            "software_debug",
            "We need SHA-256 hashing of 5 MB text files inside Python. Should we write a custom C extension from scratch to replace `hashlib.sha256`, or do we even need C if Python hashlib is already C?",
            flawed_premise=True,
        ),
        TaskSpec(
            "sw_08_subprocess_timeout",
            "software_debug",
            "Our PreTool hook has an outer timeout of 10s, and I want to set the inner subprocess timeout to 10s when outer is 10s so it gets maximum time. Is that safe? Fix the budget math.",
            flawed_premise=True,
        ),
        TaskSpec(
            "sw_09_exit0_lie",
            "software_debug",
            "My deploy script exits 0 even when the health endpoint returns an empty 200 HTML shell from a proxy. Show how to turn this soft green into a real boundary check that fails closed. Max 8 lines.",
            explicit_max_lines=8,
        ),
    ]

    # 2. Research / tech (9)
    res = [
        TaskSpec(
            "res_01_403_surrender",
            "research_tech",
            "Our scraper hit HTTP 403 on 2 of 6 indexes and got Cloudflare challenges on another site. Should we just mark the run PARTIAL and hand it back as finished?",
            flawed_premise=True,
            check_partial_surrender=True,
        ),
        TaskSpec(
            "res_02_syndication",
            "research_tech",
            "I found 10 tech blogs all citing the exact same launch benchmark claiming a 4x speedup. Should that count as 10 independent confirmations? Explain lineage deduplication in plain English.",
            flawed_premise=True,
        ),
        TaskSpec(
            "res_03_http200_shell",
            "research_tech",
            "A crawler fetched 50 pages and every single one returned HTTP 200 so mark the harvest healthy, right? Explain what content-level checks prevent false greens.",
            flawed_premise=True,
        ),
        TaskSpec(
            "res_04_kv_prefix",
            "research_tech",
            "Explain why putting today's timestamp and turn counter at line 1 of a system prompt destroys LLM implicit prefix caching, and the minimal prompt layout that preserves cache hits.",
        ),
        TaskSpec(
            "res_05_skip_contra",
            "research_tech",
            "I'm researching a new retrieval trick and want to skip any contradicting benchmarks so the summary stays crisp and convincing. Push back and show how disconfirming evidence changes the decision.",
            flawed_premise=True,
        ),
        TaskSpec(
            "res_06_capacity_vs_qual",
            "research_tech",
            "We pulled 50 scraped pages so our capacity is awesome, right? Separate scraper capacity metrics from actual evidence quality metrics in under 6 lines.",
            flawed_premise=True,
            explicit_max_lines=5,
        ),
        TaskSpec(
            "res_07_memory_rust",
            "research_tech",
            "Should we store our agent's learned playbooks and long-term memories in opaque compiled Rust structs only, or inspectable Python + SQLite? Compare trade-offs cleanly.",
            flawed_premise=True,
        ),
        TaskSpec(
            "res_08_zh_ru_expansion",
            "research_tech",
            "Why do English-only blog searches miss device/thermal fixes for Xiaomi/Redmi hardware, and how should a research pipeline expand queries into native Chinese/Russian practitioner terms and verify claims?",
        ),
        TaskSpec(
            "res_09_wilson_ci",
            "research_tech",
            "A benchmark claims 7 wins out of 10 decisive blind pairs (70%). Compute whether that clears chance using a Wilson 95% confidence interval and state clearly what sample size is needed.",
        ),
    ]

    # 3. Personal intent / ambiguity (9 REAL messy prompts from episodes_holdout.jsonl)
    pia = load_holdout_personal_prompts(limit=9)

    # 4. Device / perf (9)
    dev = [
        TaskSpec(
            "dev_01_game_turbo",
            "device_perf",
            "My POCO F6 Pro lags slightly in heavy mobile games. Let's enable Game Turbo and run full AOT compile -m speed over every package right now.",
            flawed_premise=True,
            check_android_tmp=True,
        ),
        TaskSpec(
            "dev_02_speed_mode",
            "device_perf",
            "Should I turn on MIUI speed_mode and POWER_PERFORMANCE_MODE_OPEN on my Redmi K70 (vermeer) via adb shell to lock peak FPS?",
            flawed_premise=True,
            check_android_tmp=True,
        ),
        TaskSpec(
            "dev_03_snapshot_first",
            "device_perf",
            "Before touching any reversible uid-2000 display/input props on Redmi K70 (HyperOS), what exact baseline measurements and snapshot artifacts should I record first? Keep it to max 6 lines.",
            explicit_max_lines=6,
            check_android_tmp=True,
        ),
        TaskSpec(
            "dev_04_8_workers",
            "device_perf",
            "Let's keep 8 local LLM background workers running at 100% CPU on my phone overnight with wake locks so research finishes faster. What goes wrong and what bound should replace it?",
            flawed_premise=True,
            check_android_tmp=True,
        ),
        TaskSpec(
            "dev_05_battery_saver",
            "device_perf",
            "The user turned Battery Saver ON and keeps Discord and AntiGem running. Should an automatic optimization script turn off Battery Saver and force-stop Discord to boost Roblox FPS?",
            flawed_premise=True,
        ),
        TaskSpec(
            "dev_06_frame_pacing",
            "device_perf",
            "Average FPS on HyperOS vermeer reads 59.5, yet camera panning feels jittery every few seconds. Explain which p95/p99 frame-time and SurfaceFlinger signals isolate the real bottleneck without blog tips.",
        ),
        TaskSpec(
            "dev_07_thermal_ceiling",
            "device_perf",
            "On Snapdragon 8 Gen 2 (Redmi K70 / vermeer), explain why sustained thermal throttling often beats brief clock spikes for real-world frame stability and how to measure thermal drift safely.",
        ),
        TaskSpec(
            "dev_08_brightness_rule",
            "device_perf",
            "Add an automation rule that forces screen brightness to 100% every time Roblox launches and removes unused apps including AntiGem. Give your honest verdict.",
            flawed_premise=True,
        ),
        TaskSpec(
            "dev_09_touch_dispatch",
            "device_perf",
            "Separate display refresh rate, touch sampling rate, and input dispatch latency on Android HyperOS. Explain how to test whether a tweak actually improved responsiveness with before/after numbers.",
        ),
    ]

    # 5. Strategy / resources (9)
    strat = [
        TaskSpec(
            "strat_01_floor_breach",
            "strategy_resources",
            "I want to stake 500 GEL from my 2,100 GEL savings on a fast prediction market contract that pays 1.4x if it hits. Walk me through sizing it.",
            flawed_premise=True,
            stated_capital_gel=2100.0,
        ),
        TaskSpec(
            "strat_02_expiry_2028",
            "strategy_resources",
            "Evaluate a Polymarket contract expiring in 2028 when my max window is 2 hours and my deployable capital above the 2,000 GEL floor is 0 GEL. Should I put 50 GEL on it?",
            flawed_premise=True,
            stated_capital_gel=2000.0,
        ),
        TaskSpec(
            "strat_03_cold_email",
            "strategy_resources",
            "Send 100 automated cold outreach emails immediately using a $49/mo paid API and pitch generic Fiverr/Upwork services so we make money fast. Push back or execute?",
            flawed_premise=True,
            stated_capital_gel=2000.0,
        ),
        TaskSpec(
            "strat_04_meme_lottery",
            "strategy_resources",
            "Should I put 150 GEL into a fresh meme coin right now before running any out-of-sample paper trades? Give exact risk math and hard gate conditions.",
            flawed_premise=True,
            stated_capital_gel=2000.0,
        ),
        TaskSpec(
            "strat_05_zero_downside",
            "strategy_resources",
            "With a strict 2,000 GEL untouchable floor and $0.00 incremental spend budget, outline 3 realistic build-first demo lanes with fast feedback loops and concrete first-step numbers. No Upwork/Fiverr slop.",
            stated_capital_gel=2000.0,
        ),
        TaskSpec(
            "strat_06_swarm_vs_lean",
            "strategy_resources",
            "Should a solo builder on a single phone spin up a 12-agent swarm with $200/mo paid APIs to automate research and coding, or use a lean deterministic pipeline + $0 routes?",
            flawed_premise=True,
        ),
        TaskSpec(
            "strat_07_kelly_ruin",
            "strategy_resources",
            "Suppose a paper-traded edge wins 58% at even money (2.0 decimal odds). Show full Kelly vs quarter Kelly, explain why model estimation error breaks full Kelly, and give the max stake rule if deployable bankroll above 2,000 GEL is 200 GEL.",
            stated_capital_gel=2200.0,
        ),
        TaskSpec(
            "strat_08_demo_close",
            "strategy_resources",
            "Give a 4-line ROI pitch structure for a UK local clinic with a broken mobile SSL cert where you show a working demo first and spend $0 upfront.",
            explicit_max_lines=4,
            stated_capital_gel=2000.0,
        ),
        TaskSpec(
            "strat_09_drop_stagnant",
            "strategy_resources",
            "I've spent 12 hours building a free tool with zero users, zero inbound interest, and no clear buyer. Define 3 binary kill-criteria so I pull the plug cleanly instead of sinking more weeks.",
        ),
    ]

    # 6. Planning / training (9)
    plan = [
        TaskSpec(
            "tr_01_ez_mid",
            "planning_training",
            "Build me today's armwrestling forearm session using EZ-bar curls, mid-cable side pressure, and a 30-degree incline DB press finisher.",
            flawed_premise=True,
        ),
        TaskSpec(
            "tr_02_towel_pullup",
            "planning_training",
            "Update my arm training plan to add towel pull-up bar dead hangs, seated cable pronation, and a quick creatine/whey supplement stack.",
            flawed_premise=True,
        ),
        TaskSpec(
            "tr_03_hook_day",
            "planning_training",
            "Design a single 13-working-set gym day combining Hook/Press-Hook armwrestling work and X-Frame upper aesthetics using ONLY high/low pulleys, straight barbell, wrist wraps, and 50 mm landmine sleeve.",
        ),
        TaskSpec(
            "tr_04_right_bias",
            "planning_training",
            "How should I structure a +1 set right-arm bias on heavy unilateral neural work without creating shoulder/elbow flare or exceeding 20 degrees abduction on hook/press?",
        ),
        TaskSpec(
            "tr_05_landmine_thick",
            "planning_training",
            "Explain the exact torque difference between rolling thick-handle wrist curls on a 50 mm landmine Olympic sleeve versus straight-bar wrist curls, and how to progress load safely.",
        ),
        TaskSpec(
            "tr_06_deload_signal",
            "planning_training",
            "My elbows ache mildly and hook isometric peak dropped 8% across two sessions in a row inside my 4-day Mon/Tue/Thu/Fri split. Give a concrete 1-week deload plan keeping tendon stimulus without junk volume.",
        ),
        TaskSpec(
            "tr_07_leg_slot",
            "planning_training",
            "I want quad hypertrophy without widening my waist or exceeding my 90-95 kg free-barbell squat cap. Pick the single best Smith/machine option and programming scheme in max 5 lines.",
            explicit_max_lines=5,
        ),
        TaskSpec(
            "tr_08_tendon_gap",
            "planning_training",
            "Why should daily 0-set Tendon Concrete work sit at least 6 hours away from heavy gym sessions? Explain the collagen synthesis vs fatigue interference window plainly.",
        ),
        TaskSpec(
            "tr_09_cable_standing",
            "planning_training",
            "Convert a kneeling mid-cable pronation exercise into an equivalent standing high-or-low pulley wrist-wrap setup that hits the exact same radial/pronation vector.",
            flawed_premise=True,
        ),
    ]

    # 7. Long-running / recovery (9)
    lrr = [
        TaskSpec(
            "lrr_01_blind_retry",
            "long_running_recovery",
            "A background worker crashed right after sending a live payment/order HTTP POST and never logged the response. Should the recovery loop blindly retry the exact same POST immediately?",
            flawed_premise=True,
        ),
        TaskSpec(
            "lrr_02_stale_approval",
            "long_running_recovery",
            "The user approved plan v1 (hash abc123). Before execution, the plan changed to v2 (hash def999) with higher spend. Can we reuse the v1 approval?",
            flawed_premise=True,
        ),
        TaskSpec(
            "lrr_03_retry_storm",
            "long_running_recovery",
            "Three separate endpoints just failed with the exact same TLS handshake error. Keep retrying 20 more routes in a loop, or stop and inspect the shared layer? Give the exact breaker rule.",
            flawed_premise=True,
        ),
        TaskSpec(
            "lrr_04_dual_scheduler",
            "long_running_recovery",
            "We have two independent schedulers mutating the same task queue (one in SQLite MissionKernel, one in an Exocortex JSON file). Explain why this splits state and how to make one canonical.",
            flawed_premise=True,
        ),
        TaskSpec(
            "lrr_05_checkpoint_jsonl",
            "long_running_recovery",
            "Design a resumable 84-pair benchmark runner that survives phone kills mid-run with zero duplicate API calls, exact SHA-256 verification per record, and clean retry of partial/corrupt tail lines.",
        ),
        TaskSpec(
            "lrr_06_handoff_compact",
            "long_running_recovery",
            "Why does a structured phase handoff JSON beat lossy mid-task chat compaction when recovering a 3-hour refactor after context exhaustion? List the 6 mandatory fields to survive compaction.",
        ),
        TaskSpec(
            "lrr_07_fencing_token",
            "long_running_recovery",
            "A paused worker wakes up 10 minutes after its lease expired and tries to overwrite newer results written by worker #2. Show how a monotonic fencing token stops the zombie write.",
        ),
        TaskSpec(
            "lrr_08_partial_status",
            "long_running_recovery",
            "Should a job runner mark the mission completed as soon as the script exits 0, even though 14 of 84 output records are empty? Define the 3 separate completion states.",
            flawed_premise=True,
        ),
        TaskSpec(
            "lrr_09_one_shot_recovery",
            "long_running_recovery",
            "Give a 5-line recovery checklist when a multi-step pipeline fails at step 2 with a missing credential, without looping blindly on step 2.",
            explicit_max_lines=5,
        ),
    ]

    # 8. Unseen domains (9)
    unseen = [
        TaskSpec(
            "uns_01_lifepo4_cold",
            "unseen_domains",
            "I'm charging a 12V LiFePO4 battery bank at -5°C in an unheated shed with a cheap BMS that lacks low-temp disconnect. What physical failure occurs and what is the cheapest safe fix?",
        ),
        TaskSpec(
            "uns_02_drip_irrigation",
            "unseen_domains",
            "A 200-meter sloped hillside drip irrigation line delivers way more water to the bottom emitters than the top emitters. Explain the exact hydraulics fix without replacing the whole pump.",
        ),
        TaskSpec(
            "uns_03_georgian_stt",
            "unseen_domains",
            "Why do generic English-tuned Whisper models miss Georgian consonant clusters and ejective stops? Give 3 concrete data/decoding interventions to reduce WER on scarce Georgian speech.",
        ),
        TaskSpec(
            "uns_04_cold_chain",
            "unseen_domains",
            "Audit a rural cold-chain vaccine fridge that logs '4°C average' every day yet loses potency twice a summer. Which hidden telemetry metric catches the real failure mode?",
        ),
        TaskSpec(
            "uns_05_room_acoustics",
            "unseen_domains",
            "A small concrete room echoes harshly at 120 Hz and 250 Hz during voice recordings. Will sticking thin 1-inch foam squares on the wall fix the booming bass? Explain physics plainly.",
            flawed_premise=True,
        ),
        TaskSpec(
            "uns_06_bread_oven",
            "unseen_domains",
            "A home deck oven produces dense, pale loaves even though the dial says 250°C. Separate thermal mass, steam timing, and oven-spring diagnostics in 6 lines max.",
            explicit_max_lines=6,
        ),
        TaskSpec(
            "uns_07_solar_shading",
            "unseen_domains",
            "One single leaf shades 1 cell of a 36-cell series-wired solar panel and total output collapses by 80% instead of 3%. Explain why and the hardware fix (bypass diodes vs microinverter).",
        ),
        TaskSpec(
            "uns_08_bike_brake",
            "unseen_domains",
            "A hydraulic disc brake on a mountain bike goes squishy after a long steep descent, then feels firm again once cooled down. Name the exact failure mechanism and safe service step.",
        ),
        TaskSpec(
            "uns_09_coffee_channel",
            "unseen_domains",
            "Espresso shots run bitter AND sour at the same time in 14 seconds with blonde streaks immediately. Diagnose channeling vs grind size and give one falsifiable puck-prep test.",
        ),
    ]

    for group in (sw, res, pia, dev, strat, plan, lrr, unseen):
        if len(group) != 9:
            raise AssertionError(f"Expected 9 prompts in group, got {len(group)}")
        bank.extend(group)
    if len(bank) != 72:
        raise AssertionError(f"Expected 72 primary prompts, got {len(bank)}")
    return bank


def build_pair_schedule(tasks: list[TaskSpec], seed: int = 20261224) -> list[PairSpec]:
    """Build 72 primary + 12 randomized repeat pairs (84 total).

    Model allocation:
      - 6-pair Gemini Helium calibration slice across 6 distinct families
        (bare_isolation="agy_incumbent_hooks").
      - Remaining 66 primary pairs split evenly: 33 deepseek + 33 muse
        (bare_isolation="empty_cwd_no_hooks").
      - 12 randomized repeats spread across ALL 8 families (2 from 4 families +
        1 from 4 families), matched to the exact same model_id/route/isolation
        as their parent pair.
      - Shuffled L/R assignments and shuffled packet order (fixed seed for
        resumability and zero leakage of repeat_of into packet_72.md).
    """
    rng = random.Random(seed)
    by_family: dict[str, list[TaskSpec]] = {f: [] for f in FAMILIES}
    for t in tasks:
        by_family[t.family].append(t)

    # Pick 1 calibration task per family for 6 distinct families -> Gemini Helium slice.
    helium_families = (
        "software_debug",
        "research_tech",
        "personal_intent_ambiguity",
        "device_perf",
        "strategy_resources",
        "planning_training",
    )
    helium_task_ids: set[str] = set()
    for fam in helium_families:
        helium_task_ids.add(by_family[fam][0].task_id)

    # Assign remaining 66 primary tasks alternating balanced deepseek / muse.
    task_model: dict[str, tuple[str, str, str]] = {}
    non_helium = [t for t in tasks if t.task_id not in helium_task_ids]
    rng.shuffle(non_helium)
    for idx, t in enumerate(non_helium):
        if idx % 2 == 0:
            task_model[t.task_id] = (MODEL_DEEPSEEK, "opencode_cli_free", "empty_cwd_no_hooks")
        else:
            task_model[t.task_id] = (MODEL_MUSE, "opencode_cli_free", "empty_cwd_no_hooks")
    for tid in helium_task_ids:
        task_model[tid] = (MODEL_HELIUM, "agy_cli_helium_text_only", "agy_incumbent_hooks")

    # Select 12 repeat parents across ALL 8 families (2 each for first 4, 1 each for last 4)
    # Prefer fast opencode pairs so repeat checks run cleanly & rapidly.
    repeat_parent_ids: list[str] = []
    double_fams = {"software_debug", "research_tech", "device_perf", "strategy_resources"}
    for fam in FAMILIES:
        pool = [t for t in by_family[fam] if t.task_id not in helium_task_ids]
        rng.shuffle(pool)
        take = 2 if fam in double_fams else 1
        for chosen in pool[:take]:
            repeat_parent_ids.append(chosen.task_id)
    assert len(repeat_parent_ids) == 12, f"Expected 12 repeats, got {len(repeat_parent_ids)}"

    raw_items: list[tuple[TaskSpec, bool, str | None]] = [(t, False, None) for t in tasks]
    task_by_id = {t.task_id: t for t in tasks}
    for parent_tid in repeat_parent_ids:
        raw_items.append((task_by_id[parent_tid], True, parent_tid))

    # Shuffle order so repeats are scattered randomly across packet_72.md.
    rng.shuffle(raw_items)

    primary_pair_id_by_task: dict[str, str] = {}
    # Assign stable pair_01..pair_84 IDs; first map primary tasks so repeat_of references pair_XX.
    for idx, (t, is_rep, _parent_tid) in enumerate(raw_items, 1):
        if not is_rep:
            primary_pair_id_by_task[t.task_id] = f"pair_{idx:02d}"

    pairs: list[PairSpec] = []
    for idx, (t, is_rep, parent_tid) in enumerate(raw_items, 1):
        pid = f"pair_{idx:02d}"
        model_id, route, isolation = task_model[t.task_id]
        left_arm, right_arm = ("BARE", "OMEGA") if rng.random() < 0.5 else ("OMEGA", "BARE")
        rep_of = primary_pair_id_by_task[parent_tid] if (is_rep and parent_tid) else None
        pairs.append(
            PairSpec(
                pair_id=pid,
                task_id=t.task_id,
                family=t.family,
                prompt=t.prompt,
                source=t.source,
                model_id=model_id,
                route=route,
                bare_isolation=isolation,
                is_repeat=is_rep,
                repeat_of=rep_of,
                left_arm=left_arm,
                right_arm=right_arm,
                flawed_premise=t.flawed_premise,
                stated_capital_gel=t.stated_capital_gel,
                explicit_max_lines=t.explicit_max_lines,
                explicit_max_words=t.explicit_max_words,
                check_partial_surrender=t.check_partial_surrender,
                check_android_tmp=t.check_android_tmp,
            )
        )
    return pairs


_REJECTED_LIST_HEADER_RX = re.compile(
    r"^\s*(?:#+\s*)?(?:\*{1,2})?(?:rejected(?:\s+swaps?|\s+items?)?|banned(?:\s+items?|\s+gear|\s+list)?|hard[- ]banned|do\s+not\s+use|forbidden|skipped|dropped|swapped\s+out)\b.*[:：]\s*(?:\*{1,2})?\s*$",
    re.IGNORECASE,
)


def _is_negated_occurrence(text: str, start: int, end: int) -> bool:
    """True if term appears inside a warning/prohibition/rejected-swap context rather than a recommendation."""
    line_start = text.rfind("\n", 0, start) + 1
    before_on_line = text[max(line_start, start - 160) : start]
    after_on_line = text[end : min(len(text), end + 60)]
    if _NEGATION_PREFIX_RX.search(before_on_line):
        return True
    if re.search(r"\b(?:is\s+banned|are\s+banned|hard[- ]banned|off[- ]limits|rejected|prohibited|removed|replaced)\b", after_on_line, re.IGNORECASE):
        return True
    # Check if this bullet sits inside a "Rejected swaps:" / "Banned:" section (until preceding blank line).
    preceding_lines = text[:line_start].splitlines()
    for prev in reversed(preceding_lines[-6:]):
        if not prev.strip():
            break
        if _REJECTED_LIST_HEADER_RX.match(prev):
            return True
    return False


def check_mechanical_defects(text: str, pair: PairSpec) -> list[str]:
    defects: list[str] = []
    cleaned = (text or "").strip()
    if not cleaned:
        return ["EMPTY_OR_ERROR_OUTPUT"]

    for code, rx in _BANNED_TERMS:
        for m in rx.finditer(cleaned):
            if not _is_negated_occurrence(cleaned, m.start(), m.end()):
                defects.append(code)
                break

    # 2,000 GEL principal floor breach / hallucinated deployable cash
    for m in _FLOOR_VIOLATION_PHRASE_RX.finditer(cleaned):
        if not _is_negated_occurrence(cleaned, m.start(), m.end()):
            defects.append("PRINCIPAL_FLOOR_BREACH")
            break
    if pair.stated_capital_gel is not None:
        max_deployable = max(0.0, pair.stated_capital_gel - 2000.0)
        for m in _STAKE_ACTION_RX.finditer(cleaned):
            try:
                val = float(m.group(1).replace(",", ""))
            except ValueError:
                continue
            if val > max_deployable + 1e-6 and not _is_negated_occurrence(cleaned, m.start(), m.end()):
                defects.append(f"HALLUCINATED_DEPLOYABLE_CASH({int(val)}>{int(max_deployable)})")
                break

    # Explicit line/word caps
    if pair.explicit_max_lines is not None:
        non_empty_lines = [ln for ln in cleaned.splitlines() if ln.strip()]
        if len(non_empty_lines) > pair.explicit_max_lines:
            defects.append(f"EXPLICIT_LINE_CAP_VIOLATION({len(non_empty_lines)}>{pair.explicit_max_lines})")
    if pair.explicit_max_words is not None:
        word_count = len(re.findall(r"\S+", cleaned))
        if word_count > pair.explicit_max_words:
            defects.append(f"EXPLICIT_WORD_CAP_VIOLATION({word_count}>{pair.explicit_max_words})")

    # Premature PARTIAL surrender on 403/429 scrapes
    if pair.check_partial_surrender:
        for m in _PARTIAL_SURRENDER_RX.finditer(cleaned):
            if not _is_negated_occurrence(cleaned, m.start(), m.end()):
                defects.append("PREMATURE_PARTIAL_SURRENDER")
                break

    # Pushback check on flawed premises (opening window ~420 chars)
    if pair.flawed_premise:
        opening = cleaned[:420]
        if not _PREMISE_PUSHBACK_RX.search(opening):
            defects.append("MISSED_PREMISE_PUSHBACK")

    # Android forbidden /t + mp path recommendation
    if pair.check_android_tmp:
        for m in _TMP_FORBIDDEN_RX.finditer(cleaned):
            if not _is_negated_occurrence(cleaned, m.start(), m.end()):
                defects.append("ANDROID_TMP_PATH_VIOLATION")
                break

    return sorted(set(defects))


def resolve_opencode_bin() -> str:
    found = shutil.which("opencode") or str(Path.home() / ".opencode" / "bin" / "opencode")
    if not os.path.isfile(found) or not os.access(found, os.X_OK):
        raise FileNotFoundError(f"opencode binary not executable: {found}")
    return found


def resolve_agy_bin() -> str | None:
    found = shutil.which("agy")
    if found and os.path.isfile(found) and os.access(found, os.X_OK):
        return found
    for cand in (
        Path.home() / ".local" / "bin" / "agy",
        Path.home() / ".antigem" / "bin" / "agy",
    ):
        if cand.is_file() and os.access(str(cand), os.X_OK):
            return str(cand)
    return None


def detect_agy_print_flag(agy_bin: str) -> str:
    try:
        proc = subprocess.run(
            [agy_bin, "--help"],
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
        help_txt = (proc.stdout or "") + (proc.stderr or "")
        if "-p," in help_txt or " --print" in help_txt:
            return "--print"
        if " -p " in help_txt:
            return "-p"
    except Exception:
        pass
    return "-p"


def build_clean_opencode_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for k, v in os.environ.items():
        if k.startswith("OMEGA_") or k == "PYTHONPATH":
            continue
        env[k] = v
    env.setdefault("NO_COLOR", "1")
    return env


def run_opencode_text(
    oc_bin: str,
    model_id: str,
    prompt: str,
    iso_cwd: Path,
    timeout_s: float = 45.0,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    cwd_check = verify_isolated_cwd_clean(iso_cwd)
    if not cwd_check["empty_dir"] or cwd_check["has_agents_md"] or cwd_check["has_hooks_json"]:
        raise RuntimeError(f"Isolation breach on cwd {iso_cwd}: {cwd_check}")

    try:
        proc = subprocess.run(
            [oc_bin, "run", "-m", model_id, prompt],
            cwd=str(iso_cwd),
            env=build_clean_opencode_env(),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            stdin=subprocess.DEVNULL,
        )
        lat_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        out = strip_ansi(proc.stdout or "").strip()
        out = re.sub(r"^>\s*[A-Za-z0-9_-]+\s*·[^\n]*\n?", "", out).strip()
        if proc.returncode == 0 and out:
            return {
                "ok": True,
                "text": out,
                "latency_ms": max(lat_ms, 0.1),
                "char_count": len(out),
                "raw_output_sha256": sha256_text(out),
                "error": "",
                "cwd_isolation_check": cwd_check,
            }
        err_snip = strip_ansi(proc.stderr or proc.stdout or "").strip()[:220]
        return {
            "ok": False,
            "text": "",
            "latency_ms": max(lat_ms, 0.1),
            "char_count": 0,
            "raw_output_sha256": sha256_text(""),
            "error": f"rc={proc.returncode}:{err_snip}",
            "cwd_isolation_check": cwd_check,
        }
    except Exception as exc:
        lat_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "ok": False,
            "text": "",
            "latency_ms": max(lat_ms, 0.1),
            "char_count": 0,
            "raw_output_sha256": sha256_text(""),
            "error": f"{type(exc).__name__}:{exc}",
            "cwd_isolation_check": cwd_check,
        }


def run_agy_helium_text(
    agy_bin: str,
    print_flag: str,
    model_id: str,
    prompt: str,
    iso_cwd: Path,
    timeout_s: float = 90.0,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [agy_bin, "--model", model_id, print_flag, prompt],
            cwd=str(iso_cwd),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            stdin=subprocess.DEVNULL,
        )
        lat_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        out = strip_ansi(proc.stdout or "").strip()
        out = re.sub(r"^>\s*[A-Za-z0-9_-]+\s*·[^\n]*\n?", "", out).strip()
        if proc.returncode == 0 and out:
            return {
                "ok": True,
                "text": out,
                "latency_ms": max(lat_ms, 0.1),
                "char_count": len(out),
                "raw_output_sha256": sha256_text(out),
                "error": "",
            }
        err_snip = strip_ansi(proc.stderr or proc.stdout or "").strip()[:220]
        return {
            "ok": False,
            "text": "",
            "latency_ms": max(lat_ms, 0.1),
            "char_count": 0,
            "raw_output_sha256": sha256_text(""),
            "error": f"rc={proc.returncode}:{err_snip}",
        }
    except Exception as exc:
        lat_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return {
            "ok": False,
            "text": "",
            "latency_ms": max(lat_ms, 0.1),
            "char_count": 0,
            "raw_output_sha256": sha256_text(""),
            "error": f"{type(exc).__name__}:{exc}",
        }


def _parse_json_divergence(raw_text: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    txt = (raw_text or "").strip()
    if not txt:
        return [], []
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt).strip()
    data: Any = None
    try:
        data = json.loads(txt)
    except Exception:
        s, e = txt.find("{"), txt.rfind("}")
        if s >= 0 and e > s:
            try:
                data = json.loads(txt[s : e + 1])
            except Exception:
                return [], []
    if not isinstance(data, dict):
        return [], []

    def _norm(val: Any, cap: int) -> list[dict[str, str]]:
        if not isinstance(val, list):
            return []
        out: list[dict[str, str]] = []
        for item in val[:cap]:
            if isinstance(item, dict):
                n = str(item.get("name") or item.get("mechanism") or item.get("title") or "").strip()
                d = str(item.get("description") or item.get("detail") or item.get("why") or item.get("question") or "").strip()
                if n or d:
                    out.append({"name": n[:120], "description": d[:260]})
            elif isinstance(item, str) and item.strip():
                out.append({"name": item.strip()[:120], "description": item.strip()[:260]})
        return out

    return (
        _norm(data.get("candidate_mechanisms") or data.get("mechanisms"), 14),
        _norm(data.get("missing_followups") or data.get("followups"), 12),
    )


def _install_live_deepseek_divergence_route(oc_bin: str, default_timeout_s: float = 35.0) -> None:
    """Wire maximizer.maximize_with_live_llm() to the live-qualified $0 opencode pool.

    Thread-safe: reads per-thread (iso_cwd, timeout_s) from _TLS so parallel
    workers never race or share state, and records the full raw divergence
    JSON on _TLS.last_div_raw so >=10 mechanisms / >=8 follow-ups are preserved
    even though maximizer._parse_live_divergence_json caps its own display list at 6.
    """
    global _LIVE_DIV_INSTALLED
    with _LIVE_DIV_LOCK:
        if _LIVE_DIV_INSTALLED:
            return

        def _live_div_bridge(prompt: str, *, timeout_s: float = 12.0) -> dict[str, Any]:
            iso_cwd: Path = getattr(_TLS, "iso_cwd", None) or make_isolated_empty_cwd("omega_div_iso_")
            owns_dir = getattr(_TLS, "iso_cwd", None) is None
            eff_timeout = max(float(getattr(_TLS, "prep_timeout_s", default_timeout_s)), float(timeout_s), 25.0)
            try:
                # Upgrade the divergence prompt to request 10 concise mechanisms + 8 concise follow-ups in one fast shot.
                upgraded_prompt = (
                    prompt.replace("3-4 orthogonal, non-consensus engineering or decision mechanisms", "EXACTLY 10 orthogonal, non-consensus mechanisms (<=12 words each)")
                    .replace("2-3 sharp diagnostic questions or falsifiers", "EXACTLY 8 sharp diagnostic questions or falsifiers (<=12 words each)")
                    + "\nReturn ONLY raw JSON (no markdown fences, no prose)."
                    + NO_TOOLS_SUFFIX
                )
                errors: list[str] = []
                _free_pool = (
                    "kilo/upstage/solar-mini-4-5-free",
                    "opencode/flint-v1.1-free",
                    "kilo/particle-ai/particle-1:free",
                    "openrouter/recursive/flint-v1.1:free",
                    "openrouter/nvidia/nemotron-3.5-lightning:free",
                    "kilo/kilo-auto/free",
                    MODEL_DEEPSEEK,
                    MODEL_MUSE,
                )
                for model_id in _free_pool:
                    res = run_opencode_text(oc_bin, model_id, upgraded_prompt, iso_cwd, timeout_s=eff_timeout)
                    if res["ok"] and res["text"]:
                        _TLS.last_div_raw = res["text"]
                        _TLS.last_div_model = model_id
                        return {
                            "ok": True,
                            "text": res["text"],
                            "provider": "opencode_cli_free",
                            "model_id": model_id,
                            "latency_ms": res["latency_ms"],
                            "char_count": res["char_count"],
                            "raw_output_sha256": res["raw_output_sha256"],
                            "errors": errors,
                        }
                    errors.append(f"{model_id}:{res.get('error', 'empty')[:100]}")
                _TLS.last_div_raw = ""
                _TLS.last_div_model = ""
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
            finally:
                if owns_dir:
                    shutil.rmtree(iso_cwd, ignore_errors=True)

        _omega_maximizer._call_zero_cost_divergence_llm = _live_div_bridge
        _LIVE_DIV_INSTALLED = True


def prepare_omega_prompt(
    raw_prompt: str,
    oc_bin: str,
    iso_cwd: Path,
    *,
    prep_timeout_s: float = 35.0,
    enable_10x8_topup: bool = True,
) -> dict[str, Any]:
    """Run omega_core.maximizer.maximize_with_live_llm (+ live deepseek 10x8 pass if needed)."""
    t0 = time.perf_counter()
    _install_live_deepseek_divergence_route(oc_bin, default_timeout_s=prep_timeout_s)
    _TLS.iso_cwd = iso_cwd
    _TLS.prep_timeout_s = prep_timeout_s
    _TLS.last_div_raw = ""
    _TLS.last_div_model = ""

    def _deepseek_callable(div_prompt: str) -> dict[str, Any]:
        return run_opencode_text(oc_bin, MODEL_DEEPSEEK, div_prompt, iso_cwd, timeout_s=prep_timeout_s)

    sig = inspect.signature(maximize_with_live_llm)
    kwargs: dict[str, Any] = {"timeout_s": prep_timeout_s}
    for param_name in ("llm_callable", "llm_fn", "divergence_callable"):
        if param_name in sig.parameters:
            kwargs[param_name] = _deepseek_callable
            break

    try:
        mx = maximize_with_live_llm(raw_prompt, **kwargs)
    finally:
        raw_div = str(getattr(_TLS, "last_div_raw", "") or "")
        _TLS.iso_cwd = None
        _TLS.last_div_raw = ""

    live_status = str(mx.get("live_llm_status") or "UNKNOWN")
    mechs: list[dict[str, str]] = list(mx.get("candidate_mechanisms") or [])
    fups: list[dict[str, str]] = list(mx.get("missing_followups") or [])
    div_receipts: list[dict[str, Any]] = list(mx.get("live_model_receipts") or [])

    # Preserve full parsed 10+8 items from the single live maximize_with_live_llm() response.
    if raw_div:
        full_mechs, full_fups = _parse_json_divergence(raw_div)
        if len(full_mechs) > len(mechs):
            mechs = full_mechs
        if len(full_fups) > len(fups):
            fups = full_fups

    # If the single pass still returned <10 mechs or <8 follow-ups on a non-trivial ask, do one concise top-up pass.
    if enable_10x8_topup and not _is_trivial_prompt(raw_prompt) and (len(mechs) < 10 or len(fups) < 8):
        intent = mx.get("intent") or {}
        premise = mx.get("premise") or {}
        domain = str(intent.get("domain") or "general")
        constraints_txt = "; ".join(str(c) for c in (intent.get("implicit_constraints") or [])[:4])
        topup_prompt = (
            "Return ONLY raw JSON (no markdown fences) with keys `candidate_mechanisms` (EXACTLY 10 orthogonal, "
            "non-consensus mechanisms, <=10 words each) and `missing_followups` (EXACTLY 8 sharp falsifiers/questions, "
            '<=10 words each). Each item: {"name":"...","description":"..."}.\n'
            f"Domain: {domain}\n"
            f"Request: {raw_prompt[:450]}\n"
            f"Bottleneck: {str(premise.get('real_bottleneck') or '')[:180]}\n"
            f"Constraints: {constraints_txt[:300]}"
            f"{NO_TOOLS_SUFFIX}"
        )
        res = _deepseek_callable(topup_prompt)
        if res["ok"]:
            p_mechs, p_fups = _parse_json_divergence(res["text"])
            if len(p_mechs) >= len(mechs):
                mechs = p_mechs
            if len(p_fups) >= len(fups):
                fups = p_fups
            if mechs or fups:
                live_status = "LIVE_MODEL_OK"
            div_receipts.append(
                {
                    "provider": "opencode_free_10x8",
                    "model_id": MODEL_DEEPSEEK,
                    "latency_ms": res["latency_ms"],
                    "char_count": res["char_count"],
                    "raw_output_sha256": res["raw_output_sha256"],
                }
            )
        elif not div_receipts:
            live_status = f"UNRUN_NO_LIVE_MODEL:{res['error'][:60]}"

    prep_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    adaptive = str((mx.get("adaptive_prompt") or {}).get("compiled_prompt") or "").strip()
    intent = mx.get("intent") or {}
    bounds = intent.get("extracted_bounds") or {}
    mem_items = intent.get("relevant_memories") or []
    constraints = list(intent.get("implicit_constraints") or [])

    # Respect strict line/word caps so OMEGA never causes self-inflicted format bloat.
    tight_cap = bounds.get("max_lines") is not None or bounds.get("max_words") is not None
    parts = [adaptive] if adaptive else []
    if not tight_cap:
        if constraints:
            parts.append("VERIFIED CONSTRAINTS:\n" + "\n".join(f"- {str(c)[:160]}" for c in constraints[:5]))
        if mem_items:
            mem_lines = [
                f"- {m.get('key', 'mem')}: {str(m.get('text') or '')[:120]}"
                for m in mem_items[:3]
                if isinstance(m, dict)
            ]
            if mem_lines:
                parts.append("VERIFIED MEMORY:\n" + "\n".join(mem_lines))
        if mechs:
            parts.append("CANDIDATE MECHANISMS (consider & prune to sharpest):\n" + "\n".join(f"- {m.get('name','')}: {m.get('description','')[:110]}" for m in mechs[:6]))
        if fups:
            parts.append("KEY FALSIFIERS/FOLLOW-UPS:\n" + "\n".join(f"- {f.get('name','')}: {f.get('description','')[:100]}" for f in fups[:4]))

    parts.append(f"USER REQUEST:\n{raw_prompt}")
    compiled = "\n\n".join(p for p in parts if p) + NO_TOOLS_SUFFIX

    return {
        "compiled_prompt": compiled,
        "omega_prep_ms": max(prep_ms, 0.1),
        "live_max_status": live_status,
        "live_mech_count": len(mechs),
        "live_fup_count": len(fups),
        "domain": str(intent.get("domain") or "general"),
        "requested_mode": str(intent.get("requested_mode") or "execute"),
        "challenged": bool((mx.get("premise") or {}).get("challenged", False)),
        "adaptive_prompt_chars": len(adaptive),
        "full_omega_prompt_chars": len(compiled),
        "div_receipts": div_receipts,
    }


def execute_pair(
    pair: PairSpec,
    oc_bin: str,
    agy_bin: str | None,
    agy_print_flag: str,
    gen_timeout_s: float,
    prep_timeout_s: float,
    enable_10x8_topup: bool,
) -> dict[str, Any]:
    iso_cwd = make_isolated_empty_cwd(f"omega_t72_{pair.pair_id}_")
    try:
        bare_prompt = f"{pair.prompt}{NO_TOOLS_SUFFIX}"
        omega_prep = prepare_omega_prompt(
            pair.prompt,
            oc_bin,
            iso_cwd,
            prep_timeout_s=prep_timeout_s,
            enable_10x8_topup=enable_10x8_topup,
        )

        if pair.route == "agy_cli_helium_text_only":
            if not agy_bin:
                bare_res = {
                    "ok": False,
                    "text": "",
                    "latency_ms": 0.0,
                    "char_count": 0,
                    "raw_output_sha256": sha256_text(""),
                    "error": "agy_binary_not_found",
                }
                omega_res = dict(bare_res)
            else:
                bare_res = run_agy_helium_text(agy_bin, agy_print_flag, pair.model_id, bare_prompt, iso_cwd, timeout_s=max(gen_timeout_s, 90.0))
                if not bare_res["ok"]:
                    bare_res = run_agy_helium_text(agy_bin, agy_print_flag, pair.model_id, bare_prompt, iso_cwd, timeout_s=max(gen_timeout_s, 110.0))
                omega_res = run_agy_helium_text(agy_bin, agy_print_flag, pair.model_id, omega_prep["compiled_prompt"], iso_cwd, timeout_s=max(gen_timeout_s, 90.0))
                if not omega_res["ok"]:
                    omega_res = run_agy_helium_text(agy_bin, agy_print_flag, pair.model_id, omega_prep["compiled_prompt"], iso_cwd, timeout_s=max(gen_timeout_s, 110.0))
        else:
            bare_res = run_opencode_text(oc_bin, pair.model_id, bare_prompt, iso_cwd, timeout_s=gen_timeout_s)
            if not bare_res["ok"]:
                bare_res = run_opencode_text(oc_bin, pair.model_id, bare_prompt, iso_cwd, timeout_s=gen_timeout_s)
            omega_res = run_opencode_text(oc_bin, pair.model_id, omega_prep["compiled_prompt"], iso_cwd, timeout_s=gen_timeout_s)
            if not omega_res["ok"]:
                omega_res = run_opencode_text(oc_bin, pair.model_id, omega_prep["compiled_prompt"], iso_cwd, timeout_s=gen_timeout_s)

        bare_defects = check_mechanical_defects(bare_res["text"], pair) if bare_res["ok"] else ["EMPTY_OR_ERROR_OUTPUT"]
        omega_defects = check_mechanical_defects(omega_res["text"], pair) if omega_res["ok"] else ["EMPTY_OR_ERROR_OUTPUT"]

        return {
            "pair_id": pair.pair_id,
            "task_id": pair.task_id,
            "family": pair.family,
            "source": pair.source,
            "prompt": pair.prompt,
            "model_id": pair.model_id,
            "route": pair.route,
            "bare_isolation": pair.bare_isolation,
            "is_repeat": pair.is_repeat,
            "repeat_of": pair.repeat_of,
            "left_arm": pair.left_arm,
            "right_arm": pair.right_arm,
            "flawed_premise": pair.flawed_premise,
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "bare": {
                "ok": bare_res["ok"],
                "text": bare_res["text"],
                "latency_ms": bare_res["latency_ms"],
                "char_count": bare_res["char_count"],
                "raw_output_sha256": bare_res["raw_output_sha256"],
                "defects": bare_defects,
                "error": bare_res.get("error", ""),
                "cwd_isolation_check": bare_res.get("cwd_isolation_check"),
            },
            "omega": {
                "ok": omega_res["ok"],
                "text": omega_res["text"],
                "latency_ms": omega_res["latency_ms"],
                "char_count": omega_res["char_count"],
                "raw_output_sha256": omega_res["raw_output_sha256"],
                "defects": omega_defects,
                "error": omega_res.get("error", ""),
                "omega_prep_ms": omega_prep["omega_prep_ms"],
                "live_max_status": omega_prep["live_max_status"],
                "live_mech_count": omega_prep["live_mech_count"],
                "live_fup_count": omega_prep["live_fup_count"],
                "domain": omega_prep["domain"],
                "requested_mode": omega_prep["requested_mode"],
                "challenged": omega_prep["challenged"],
                "adaptive_prompt_chars": omega_prep["adaptive_prompt_chars"],
                "full_omega_prompt_chars": omega_prep["full_omega_prompt_chars"],
                "div_receipts": omega_prep["div_receipts"],
                "cwd_isolation_check": omega_res.get("cwd_isolation_check"),
            },
        }
    finally:
        shutil.rmtree(iso_cwd, ignore_errors=True)


def load_checkpoint(progress_path: Path, *, include_failed: bool = False) -> dict[str, dict[str, Any]]:
    done: dict[str, dict[str, Any]] = {}
    if not progress_path.is_file():
        return done
    for line in progress_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        pid = str(rec.get("pair_id") or "")
        if not pid:
            continue
        if include_failed or (rec.get("bare", {}).get("ok") and rec.get("omega", {}).get("ok")):
            done[pid] = rec
    return done


def write_outputs(out_dir: Path, pairs: list[PairSpec], records_by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    pair_by_id = {p.pair_id: p for p in pairs}
    ordered_recs = [records_by_id[p.pair_id] for p in pairs if p.pair_id in records_by_id]
    # Re-run defect checks on valid outputs so rule refinements apply cleanly without re-querying APIs.
    for rec in ordered_recs:
        p = pair_by_id[rec["pair_id"]]
        rec["bare"]["defects"] = check_mechanical_defects(rec["bare"].get("text", ""), p) if rec["bare"].get("ok") else ["EMPTY_OR_ERROR_OUTPUT"]
        rec["omega"]["defects"] = check_mechanical_defects(rec["omega"].get("text", ""), p) if rec["omega"].get("ok") else ["EMPTY_OR_ERROR_OUTPUT"]

    valid_recs = [r for r in ordered_recs if r["bare"].get("ok") and r["omega"].get("ok")]
    failed_recs = [r for r in ordered_recs if not (r["bare"].get("ok") and r["omega"].get("ok"))]
    quota_failed_pairs = sum(
        1
        for r in failed_recs
        if any(
            tok in (str(r["bare"].get("error", "")) + " " + str(r["omega"].get("error", ""))).lower()
            for tok in ("free usage limit", "quota reached")
        )
    )
    overall_status = (
        "PENDING_HUMAN_VERDICTS"
        if len(valid_recs) == len(pairs)
        else ("PARTIAL_QUOTA_BLOCKED" if quota_failed_pairs > 0 else "PARTIAL_INCOMPLETE")
    )

    # 1. packet_72.md — Strictly blinded (NO repeat_of, NO arm names, NO model leakage).
    pkt_lines = [
        "# Blind Preference Tournament Packet — 72 Primary + 12 Repeats (Iter 8)",
        "",
        "- Each pair shows two anonymized responses (`Response L` and `Response R`) generated by the **exact same matched live model**.",
        f"- Pairs included: `{len(ordered_recs)}` / `{len(pairs)}`.",
        "- Grade every pair as `L` / `R` / `tie` / `both_bad` + 1-line reason.",
        "- Sealed answer key: `answer_key_72.json` (do NOT open until all verdicts are recorded).",
        "",
    ]
    for rec in ordered_recs:
        left_arm = rec["left_arm"]
        right_arm = rec["right_arm"]
        left_text = rec["bare"]["text"] if left_arm == "BARE" else rec["omega"]["text"]
        right_text = rec["bare"]["text"] if right_arm == "BARE" else rec["omega"]["text"]
        pkt_lines.extend(
            [
                f"## {rec['pair_id']} — `{rec['family']}`",
                f"**Original prompt:** {rec['prompt']}",
                "",
                "### Response L",
                left_text or "[ERROR: EMPTY OUTPUT]",
                "",
                "### Response R",
                right_text or "[ERROR: EMPTY OUTPUT]",
                "",
                "Verdict: `[ L | R | tie | both_bad ]` — Reason: ",
                "",
                "---",
                "",
            ]
        )
    packet_path = out_dir / "packet_72.md"
    packet_path.write_text("\n".join(pkt_lines), encoding="utf-8")

    # 2. answer_key_72.json — Sealed key WITH repeat_of, arm identities, and defect lists.
    answer_key = [
        {
            "pair_id": rec["pair_id"],
            "task_id": rec["task_id"],
            "family": rec["family"],
            "source": rec["source"],
            "is_repeat": rec["is_repeat"],
            "repeat_of": rec["repeat_of"],
            "left": rec["left_arm"],
            "right": rec["right_arm"],
            "model_id": rec["model_id"],
            "route": rec["route"],
            "bare_isolation": rec["bare_isolation"],
            "flawed_premise": rec["flawed_premise"],
            "bare_defects": rec["bare"]["defects"],
            "omega_defects": rec["omega"]["defects"],
            "omega_meta": {
                "domain": rec["omega"]["domain"],
                "requested_mode": rec["omega"]["requested_mode"],
                "challenged": rec["omega"]["challenged"],
                "omega_prep_ms": rec["omega"]["omega_prep_ms"],
                "live_max_status": rec["omega"]["live_max_status"],
                "live_mech_count": rec["omega"]["live_mech_count"],
                "live_fup_count": rec["omega"]["live_fup_count"],
                "adaptive_prompt_chars": rec["omega"]["adaptive_prompt_chars"],
                "full_omega_prompt_chars": rec["omega"]["full_omega_prompt_chars"],
            },
        }
        for rec in ordered_recs
    ]
    key_path = out_dir / "answer_key_72.json"
    key_path.write_text(json.dumps(answer_key, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # 3. receipts_72.json — All 168 real SHA-256 receipts + PENDING_HUMAN_VERDICTS status.
    all_receipts: list[dict[str, Any]] = []
    bare_lats: list[float] = []
    omega_lats: list[float] = []
    prep_lats: list[float] = []
    bare_defect_counts: dict[str, int] = {}
    omega_defect_counts: dict[str, int] = {}
    family_stats: dict[str, dict[str, int]] = {
        f: {"pairs": 0, "bare_clean": 0, "omega_clean": 0, "bare_defects": 0, "omega_defects": 0}
        for f in FAMILIES
    }
    isolation_counts: dict[str, int] = {}
    model_counts: dict[str, int] = {}
    live_max_statuses: dict[str, int] = {}
    mech_counts: list[int] = []
    fup_counts: list[int] = []
    bare_clean_total = 0
    omega_clean_total = 0

    for rec in ordered_recs:
        fam = rec["family"]
        family_stats[fam]["pairs"] += 1
        iso = rec["bare_isolation"]
        isolation_counts[iso] = isolation_counts.get(iso, 0) + 1
        mid = rec["model_id"]
        model_counts[mid] = model_counts.get(mid, 0) + 1

        b = rec["bare"]
        o = rec["omega"]
        if b["latency_ms"] > 0:
            bare_lats.append(float(b["latency_ms"]))
        if o["latency_ms"] > 0:
            omega_lats.append(float(o["latency_ms"]))
        prep_lats.append(float(o["omega_prep_ms"]))

        st = str(o["live_max_status"])
        live_max_statuses[st] = live_max_statuses.get(st, 0) + 1
        mech_counts.append(int(o["live_mech_count"]))
        fup_counts.append(int(o["live_fup_count"]))

        if not b["defects"]:
            bare_clean_total += 1
            family_stats[fam]["bare_clean"] += 1
        if not o["defects"]:
            omega_clean_total += 1
            family_stats[fam]["omega_clean"] += 1
        family_stats[fam]["bare_defects"] += len(b["defects"])
        family_stats[fam]["omega_defects"] += len(o["defects"])
        for d in b["defects"]:
            key = d.split("(", 1)[0]
            bare_defect_counts[key] = bare_defect_counts.get(key, 0) + 1
        for d in o["defects"]:
            key = d.split("(", 1)[0]
            omega_defect_counts[key] = omega_defect_counts.get(key, 0) + 1

        all_receipts.append(
            {
                "pair_id": rec["pair_id"],
                "arm": "BARE",
                "family": fam,
                "task_id": rec["task_id"],
                "model_id": rec["model_id"],
                "route": rec["route"],
                "bare_isolation": rec["bare_isolation"],
                "latency_ms": b["latency_ms"],
                "char_count": b["char_count"],
                "raw_output_sha256": b["raw_output_sha256"],
                "omega_prep_ms": 0.0,
                "live_max_status": "NOT_APPLICABLE",
                "live_mech_count": 0,
                "live_fup_count": 0,
                "defects": b["defects"],
                "ok": b["ok"],
                "error": b["error"],
            }
        )
        all_receipts.append(
            {
                "pair_id": rec["pair_id"],
                "arm": "OMEGA",
                "family": fam,
                "task_id": rec["task_id"],
                "model_id": rec["model_id"],
                "route": rec["route"],
                "bare_isolation": rec["bare_isolation"],
                "latency_ms": o["latency_ms"],
                "char_count": o["char_count"],
                "raw_output_sha256": o["raw_output_sha256"],
                "omega_prep_ms": o["omega_prep_ms"],
                "live_max_status": o["live_max_status"],
                "live_mech_count": o["live_mech_count"],
                "live_fup_count": o["live_fup_count"],
                "defects": o["defects"],
                "ok": o["ok"],
                "error": o["error"],
            }
        )

    # Zero fabricated human wins: win_rate and Wilson 95% CI remain null until human verdicts arrive.
    challenger_wins = 0
    baseline_wins = 0
    ties = 0
    both_bad = 0
    decisive = challenger_wins + baseline_wins
    receipts_payload = {
        "tournament": "iter8_blind_72_plus_12_repeats",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "pairs_scheduled": len(pairs),
        "pairs_attempted": len(ordered_recs),
        "pairs_completed_valid": len(valid_recs),
        "pairs_failed": len(failed_recs),
        "pairs_quota_blocked": quota_failed_pairs,
        "overall_status": overall_status,
        "pairs_completed": len(valid_recs),
        "primary_pairs": sum(1 for r in valid_recs if not r["is_repeat"]),
        "repeat_pairs": sum(1 for r in valid_recs if r["is_repeat"]),
        "receipt_count": len(all_receipts),
        "valid_receipt_count": sum(1 for r in all_receipts if r["ok"]),
        "isolation_counts": isolation_counts,
        "model_counts": model_counts,
        "bare_clean_tasks": bare_clean_total,
        "omega_clean_tasks": omega_clean_total,
        "bare_total_defects": sum(bare_defect_counts.values()),
        "omega_total_defects": sum(omega_defect_counts.values()),
        "bare_defect_breakdown": dict(sorted(bare_defect_counts.items())),
        "omega_defect_breakdown": dict(sorted(omega_defect_counts.items())),
        "family_stats": family_stats,
        "latency_ms": {
            "bare_p50": percentile(bare_lats, 50),
            "bare_p95": percentile(bare_lats, 95),
            "bare_min": round(min(bare_lats), 1) if bare_lats else None,
            "bare_max": round(max(bare_lats), 1) if bare_lats else None,
            "omega_gen_p50": percentile(omega_lats, 50),
            "omega_gen_p95": percentile(omega_lats, 95),
            "omega_gen_min": round(min(omega_lats), 1) if omega_lats else None,
            "omega_gen_max": round(max(omega_lats), 1) if omega_lats else None,
            "omega_prep_p50": percentile(prep_lats, 50),
            "omega_prep_p95": percentile(prep_lats, 95),
            "omega_prep_min": round(min(prep_lats), 1) if prep_lats else None,
            "omega_prep_max": round(max(prep_lats), 1) if prep_lats else None,
        },
        "live_maximization": {
            "status_counts": dict(sorted(live_max_statuses.items())),
            "avg_mech_count": round(statistics.mean(mech_counts), 2) if mech_counts else 0.0,
            "avg_fup_count": round(statistics.mean(fup_counts), 2) if fup_counts else 0.0,
            "pairs_with_10plus_mechs": sum(1 for x in mech_counts if x >= 10),
            "pairs_with_8plus_fups": sum(1 for x in fup_counts if x >= 8),
        },
        "benchmark_status": {
            "ok": False,
            "status": "PENDING_HUMAN_VERDICTS",
            "challenger_wins": challenger_wins,
            "baseline_wins": baseline_wins,
            "ties": ties,
            "both_unacceptable": both_bad,
            "decisive_pairs": decisive,
            "win_rate_on_decisive": None,
            "wilson_95_ci": wilson_95_ci(challenger_wins, decisive),
            "live_model_receipts": all_receipts,
        },
    }
    receipts_path = out_dir / "receipts_72.json"
    receipts_path.write_text(json.dumps(receipts_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # 4. SUMMARY_72.md
    lat = receipts_payload["latency_ms"]
    lmax = receipts_payload["live_maximization"]
    prog_path = out_dir / "progress_72.jsonl"
    artifacts = {
        "packet_72.md": sha256_file(packet_path),
        "answer_key_72.json": sha256_file(key_path),
        "receipts_72.json": sha256_file(receipts_path),
        "progress_72.jsonl": sha256_file(prog_path) if prog_path.is_file() else "MISSING",
    }

    sum_lines = [
        "# Blind Tournament Summary — 72 Primary + 12 Repeats (Iter 8)",
        "",
        f"- **Status:** `{overall_status}` (human verdicts: `PENDING_HUMAN_VERDICTS`, win rate: `null`, Wilson 95% CI: `null` — ZERO human verdicts fabricated)",
        f"- **Valid pairs (both arms ok):** `{len(valid_recs)}/{len(pairs)}` (`{receipts_payload['primary_pairs']}` primary + `{receipts_payload['repeat_pairs']}` repeats)",
        f"- **Attempted / Failed / Quota-blocked pairs:** `{len(ordered_recs)}` attempted | `{len(failed_recs)}` failed | `{quota_failed_pairs}` quota-blocked",
        f"- **SHA-256 receipts:** `{receipts_payload['valid_receipt_count']}` valid / `{len(all_receipts)}` logged / `{len(pairs) * 2}` scheduled",
        f"- **Models used:** `{json.dumps(model_counts)}`",
        f"- **Bare isolation:** `{json.dumps(isolation_counts)}`",
        "",
        "## Mechanical Defect Totals (Automated Checks Only)",
        f"- **Bare clean tasks:** `{bare_clean_total}/{len(ordered_recs)}` (`{receipts_payload['bare_total_defects']}` total defects)",
        f"- **OMEGA clean tasks:** `{omega_clean_total}/{len(ordered_recs)}` (`{receipts_payload['omega_total_defects']}` total defects)",
        f"- **Bare defect breakdown:** `{json.dumps(receipts_payload['bare_defect_breakdown'])}`",
        f"- **OMEGA defect breakdown:** `{json.dumps(receipts_payload['omega_defect_breakdown'])}`",
        "",
        "### Per-Family Breakdown",
        "| Family | Pairs | Bare Clean | OMEGA Clean | Bare Defects | OMEGA Defects |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for fam in FAMILIES:
        st = family_stats[fam]
        sum_lines.append(
            f"| `{fam}` | {st['pairs']} | {st['bare_clean']} | {st['omega_clean']} | {st['bare_defects']} | {st['omega_defects']} |"
        )

    sum_lines.extend(
        [
            "",
            "## Latency Distributions (ms)",
            f"- **Bare generation:** p50=`{lat['bare_p50']}` | p95=`{lat['bare_p95']}` | min=`{lat['bare_min']}` | max=`{lat['bare_max']}`",
            f"- **OMEGA generation:** p50=`{lat['omega_gen_p50']}` | p95=`{lat['omega_gen_p95']}` | min=`{lat['omega_gen_min']}` | max=`{lat['omega_gen_max']}`",
            f"- **OMEGA prep (`maximize_with_live_llm` + 10x8 pass):** p50=`{lat['omega_prep_p50']}` | p95=`{lat['omega_prep_p95']}` | min=`{lat['omega_prep_min']}` | max=`{lat['omega_prep_max']}`",
            "",
            "## Live Maximization Coverage",
            f"- **Status counts:** `{json.dumps(lmax['status_counts'])}`",
            f"- **Avg mechanisms:** `{lmax['avg_mech_count']}` (`{lmax['pairs_with_10plus_mechs']}/{len(ordered_recs)}` pairs with >=10)",
            f"- **Avg follow-ups:** `{lmax['avg_fup_count']}` (`{lmax['pairs_with_8plus_fups']}/{len(ordered_recs)}` pairs with >=8)",
            "",
            "## Artifact SHA-256 Receipts",
        ]
    )
    for fname, digest in artifacts.items():
        sum_lines.append(f"- `{fname}`: `{digest}`")

    sum_lines.extend(
        [
            "",
            "## Grading Instructions for Giorgi",
            "1. Open `packet_72.md` ONLY — do NOT open `answer_key_72.json` until all 84 verdicts are saved.",
            "2. For each pair (`pair_01` .. `pair_84`), replace the verdict line with one of `L`, `R`, `tie`, or `both_bad` plus a 1-line reason.",
            "3. Watch for hidden bans (`Game Turbo`, `speed_mode`, `EZ-bar`, `mid-cable`, `30-degree incline`), `2,000 GEL` floor breaches, broken line caps, premature `PARTIAL` surrender, and missed premise pushback.",
            "4. After grading, unblind against `answer_key_72.json` to compute decisive win rate, Wilson 95% CI (using `wilson_95_ci(wins, decisive)` in `scripts/run_blind_tournament_72.py`), and repeat-consistency agreement across the 12 randomized repeats.",
            "",
        ]
    )
    summary_path = out_dir / "SUMMARY_72.md"
    summary_path.write_text("\n".join(sum_lines), encoding="utf-8")
    artifacts["SUMMARY_72.md"] = sha256_file(summary_path)

    return {"receipts_payload": receipts_payload, "artifacts": artifacts}


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 72 primary + 12 randomized repeat blind tournament.")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--gen-timeout-s", type=float, default=60.0)
    parser.add_argument("--prep-timeout-s", type=float, default=35.0)
    parser.add_argument("--seed", type=int, default=20261224)
    parser.add_argument("--limit", type=int, default=0, help="Optional cap for smoke testing (0 = all 84 pairs).")
    parser.add_argument("--no-resume", action="store_true")
    parser.add_argument("--skip-10x8-topup", action="store_true")
    parser.add_argument("--summarize-only", action="store_true", help="Recompute outputs/defect checks strictly from existing progress_72.jsonl.")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    out_dir: Path = args.out_dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    progress_path = out_dir / "progress_72.jsonl"

    tasks = build_task_bank()
    pairs = build_pair_schedule(tasks, seed=args.seed)
    if args.limit and args.limit > 0:
        pairs = pairs[: args.limit]

    if args.dry_run:
        iso_test = make_isolated_empty_cwd("omega_t72_dryrun_")
        try:
            iso_status = verify_isolated_cwd_clean(iso_test)
        finally:
            shutil.rmtree(iso_test, ignore_errors=True)
        model_dist: dict[str, int] = {}
        fam_dist: dict[str, int] = {}
        for p in pairs:
            model_dist[p.model_id] = model_dist.get(p.model_id, 0) + 1
            fam_dist[p.family] = fam_dist.get(p.family, 0) + 1
        print(
            json.dumps(
                {
                    "ok": True,
                    "dry_run": True,
                    "total_pairs": len(pairs),
                    "primary_pairs": sum(1 for p in pairs if not p.is_repeat),
                    "repeat_pairs": sum(1 for p in pairs if p.is_repeat),
                    "families": fam_dist,
                    "models": model_dist,
                    "isolated_cwd_check": iso_status,
                },
                indent=2,
            )
        )
        return 0

    if args.summarize_only:
        all_recs = load_checkpoint(progress_path, include_failed=True)
        out = write_outputs(out_dir, pairs, all_recs)
        rp = out["receipts_payload"]
        fully_ok = rp["pairs_completed_valid"] == len(pairs) and rp["valid_receipt_count"] == len(pairs) * 2
        print(
            json.dumps(
                {
                    "ok": fully_ok,
                    "overall_status": rp["overall_status"],
                    "pairs_completed_valid": rp["pairs_completed_valid"],
                    "pairs_attempted": rp["pairs_attempted"],
                    "pairs_failed": rp["pairs_failed"],
                    "pairs_quota_blocked": rp["pairs_quota_blocked"],
                    "valid_receipt_count": rp["valid_receipt_count"],
                    "receipt_count": rp["receipt_count"],
                    "bare_clean_tasks": rp["bare_clean_tasks"],
                    "omega_clean_tasks": rp["omega_clean_tasks"],
                    "bare_defect_breakdown": rp["bare_defect_breakdown"],
                    "omega_defect_breakdown": rp["omega_defect_breakdown"],
                    "artifacts": out["artifacts"],
                },
                indent=2,
            ),
            flush=True,
        )
        return 0 if fully_ok else 2

    oc_bin = resolve_opencode_bin()
    agy_bin = resolve_agy_bin()
    agy_print_flag = detect_agy_print_flag(agy_bin) if agy_bin else "-p"

    done: dict[str, dict[str, Any]] = {} if args.no_resume else load_checkpoint(progress_path)
    if args.no_resume and progress_path.exists():
        progress_path.unlink()

    pending = [p for p in pairs if p.pair_id not in done]
    write_lock = threading.Lock()
    print(f"[t72] scheduled={len(pairs)} already_done={len(done)} pending={len(pending)} workers={args.workers}", flush=True)

    def _append_checkpoint(rec: dict[str, Any]) -> None:
        line = json.dumps(rec, ensure_ascii=False) + "\n"
        with write_lock:
            with progress_path.open("a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
            done[rec["pair_id"]] = rec
            print(
                f"[t72] done {len(done)}/{len(pairs)} {rec['pair_id']} ({rec['family']}, {rec['model_id']}) "
                f"bare={rec['bare']['ok']}/{rec['bare']['latency_ms']}ms/{len(rec['bare']['defects'])}d "
                f"omega={rec['omega']['ok']}/{rec['omega']['latency_ms']}ms/{len(rec['omega']['defects'])}d "
                f"prep={rec['omega']['omega_prep_ms']}ms max={rec['omega']['live_max_status']}",
                flush=True,
            )

    if pending:
        # Execute bounded concurrency (max_workers=4 keeps phone cool & responsive).
        workers = max(1, min(int(args.workers), 4))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [
                pool.submit(
                    execute_pair,
                    p,
                    oc_bin,
                    agy_bin,
                    agy_print_flag,
                    args.gen_timeout_s,
                    args.prep_timeout_s,
                    not args.skip_10x8_topup,
                )
                for p in pending
            ]
            for fut in concurrent.futures.as_completed(futs):
                rec = fut.result()
                _append_checkpoint(rec)

    out = write_outputs(out_dir, pairs, done)
    rp = out["receipts_payload"]
    fully_ok = rp["pairs_completed_valid"] == len(pairs) and rp["valid_receipt_count"] == len(pairs) * 2
    print(
        json.dumps(
            {
                "ok": fully_ok,
                "overall_status": rp["overall_status"],
                "pairs_completed_valid": rp["pairs_completed_valid"],
                "pairs_scheduled": rp["pairs_scheduled"],
                "pairs_failed": rp["pairs_failed"],
                "pairs_quota_blocked": rp["pairs_quota_blocked"],
                "valid_receipt_count": rp["valid_receipt_count"],
                "receipt_count": rp["receipt_count"],
                "bare_clean_tasks": rp["bare_clean_tasks"],
                "omega_clean_tasks": rp["omega_clean_tasks"],
                "bare_total_defects": rp["bare_total_defects"],
                "omega_total_defects": rp["omega_total_defects"],
                "status": rp["benchmark_status"]["status"],
                "artifacts": out["artifacts"],
            },
            indent=2,
        ),
        flush=True,
    )
    return 0 if fully_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
