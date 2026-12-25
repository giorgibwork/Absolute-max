"""OMEGA APEX v13.0 — Hard Code-Level Cognitive Kernel (`omega cognitive`).

Enforces Giorgi's maximized, find-a-way, non-consensus, code-owned thinking as
DETERMINISTIC EXECUTABLE CODE across PreToolUse, PostToolUse, PreInvocation, Stop,
Critic, and OpenCode — NOT just advisory prompts:

1. Per-Turn Cognitive State Machine (`state/<conv_id>.cognitive.json`, <1ms flock-safe):
   - Detects real tool WALL_EVENTs (`No matching distribution`, `ModuleNotFoundError`,
     `rate limit`, `blocked`, `Permission denied`, `not installed`, non-zero exit).
   - Tracks which orthogonal $0 Bypass Rungs were actually executed after a wall:
       [1] root_cause_probe    (inspect schema/error/binary/config directly)
       [2] native_clang        (compile C/C++/NEON binary locally with clang/make)
       [3] cloud_offload       (dispatch $0 Ubuntu GitHub Actions compute/test sandbox)
       [4] multimodal_gemini   ($0 Gemini 3 Flash Vision/Audio inlineData pipeline)
       [5] stdlib_rewrite      (pure-stdlib/FFmpeg/SQLite zero-wheel implementation)
       [6] primary_research    (33-index CN/RU/EN/GitHub-issue primary sweep)
   - Tracks per-turn `search_web_count`, `omega_research_ran`, and `raw_edit_count`.

2. PreToolUse Hard Cognitive Gate (`check_pre_tool_cognition`):
   - DENY hard user vetoes (`speed_mode`, `POWER_PERFORMANCE_MODE_OPEN`, `pm uninstall/disable`).
   - DENY lazy `search_web` spam (5th+ raw search in one turn without `omega research`).
   - DENY serial raw `edit_file`/`write_file` waste (7th+ raw workspace code edit in one turn -> forces `omega-code <script.py>`).
   - DENY mid-chat `~/.gemini/config/` direct edits (wipes 99% KV cache -> forces `omega config-stage add`).

3. Stop-Hook Hard Veto Gate (`audit_stop_cognition` + `audit_draft_cognition`):
   - Physically vetoes (`decision: continue`) on:
       - `P0:PREMATURE_SURRENDER` (claims limit/wall without exhausting >=2 orthogonal $0 bypasses)
       - `P0:CONFIRMATION_WASTE`  (asks "want me to apply" / "say go" on actionable tasks)
       - `P0:OWNERSHIP_ABDICATION` ("should work" / "you can try" / "hopefully" after code edits)
       - `P1:MEDIOCRE_CEILING`    (consensus cliches or zero-mechanism list on 100x/maximize/optimize tasks)
       - `P1:BLOG_SLOP_GAMEPLAN` (debunked `dumpsys gfxinfo`-for-3D-GPU / `MemFree` myths, or >=3 generic
         consumer blog tips with no file-path/measured/AOSP-kernel-Touch-IC-CN 红米K70 evidence)

Pure DAG leaf: imports ONLY stdlib + __init__ + errors (ZERO circular imports!).
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths, locked_file_op
from .errors import swallow as _omega_swallow

BYPASS_RUNGS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("venv_capability_audit", "Inventory dormant .venv/.pth packages, local binaries & errors.jsonl via `omega capabilities`", re.compile(r"\b(?:omega\s+capabilities|capability_radar|ensure_venv_site_packages|site-packages|\.pth|importlib\.util\.find_spec)\b", re.IGNORECASE)),
    ("sanctioned_alt_endpoint", "Pivot to alternate sanctioned open APIs, JSON/Atom/RSS feeds, Wayback/Arctic-Shift mirrors, or curl_cffi TLS", re.compile(r"\b(?:curl_cffi|scrapling|trafilatura|wayback|arctic[-_ ]?shift|openalex|crossref|himalayas|jobicy|workingnomads|superteam|algolia)\b", re.IGNORECASE)),
    ("structural_reformulation", "Parallelize, decompose, pipeline, or apply AST/graph/symbolic math (`ThreadPoolExecutor`, `CodeGraph`, `sympy`)", re.compile(r"\b(?:ThreadPoolExecutor|blast_radius|verify_math_claims|sympy|networkx|ast\.parse|parallel\s+fan-?out)\b", re.IGNORECASE)),
    ("root_cause_probe", "Inspect exact schema/log/binary/env in 1 command", re.compile(r"\b(?:sqlite3|pragma|gh\s+run\s+view|ast_outline|readelf|nm\b|ldd|pip\s+index|inspect|errors\.jsonl)\b", re.IGNORECASE)),
    ("native_clang", "Compile native ARM64 C/C++ binary with clang/make", re.compile(r"\b(?:clang\+?\+?|make\s+-|gcc\b|-march=armv8)\b", re.IGNORECASE)),
    ("cloud_offload", "Offload heavy build/test/sweep to $0 GitHub Actions Ubuntu runner", re.compile(r"\b(?:omega\s+cloud|gh\s+workflow\s+run|bounty-verify|omega_cloud_army)\b", re.IGNORECASE)),
    ("multimodal_gemini", "Use $0 Gemini 3 Flash REST Vision/Audio inlineData", re.compile(r"\b(?:inlineData|voice_transcribe|extract_neural_pose|omega\s+voice|gemini-3-flash)\b", re.IGNORECASE)),
    ("stdlib_rewrite", "Pure-stdlib + native FFmpeg/SQLite zero-wheel engine", re.compile(r"\b(?:ffmpeg|omega\s+codemode|omega\s+biomech|sqlite3\.connect)\b", re.IGNORECASE)),
    ("primary_research", "Run 33-index CN/RU/EN/hostile primary-source research", re.compile(r"\b(?:omega\s+research|omega\s+deep-harvest|omega\s+expert|omega\s+browse)\b", re.IGNORECASE)),
)

_SHARED_PROBE_TOOLS = frozenset({"read_file", "view_file", "list_dir", "grep_search", "find_by_name"})
_FILE_LINE_CITE_RX = re.compile(r"[\w./-]+\.(?:py|js|mjs|ts|rs|json|sh|md|yaml|yml|toml):\d+", re.IGNORECASE)
VIRTUE_EXCUSE_RX = re.compile(
    r"\b(?:structurally\s+coupled|for\s+test\s+compliance|safer\s+to\s+skip|"
    r"intentionally\s+skipped|left\s+(?:broken|unfixed|as[- ]is)\s+for\s+(?:safety|stability)|"
    r"skipping\s+(?:the\s+)?(?:check|test|verification)\s+for\s+(?:safety|speed|stability))\b",
    re.IGNORECASE,
)

WALL_SIGNAL_RX = re.compile(
    r"(?:No matching distribution|ModuleNotFoundError|ImportError|Permission denied|"
    r"rate limit|429|403|Illegal instruction|SIGILL|not installed|command not found|"
    r"blocked|cannot install|wheel.*not found|FileNotFoundError|OperationalError)",
    re.IGNORECASE,
)

# Hard user-vetoed device mutations (NEVER run — ignore read-only grep/echo/test reads)
_READONLY_PREFIX_RX = re.compile(r"^\s*(?:grep|rg|echo|printf|cat|head|tail|git\s+diff|git\s+log|python3?\s+-m\s+unittest|pytest)\b", re.IGNORECASE)
USER_VETO_CMD_RX = re.compile(
    r"(?:settings\s+put\s+\w+\s+(?:speed_mode|POWER_PERFORMANCE_MODE_OPEN)\b|"
    r"\bpm\s+(?:uninstall|disable-user|disable)\b)",
    re.IGNORECASE,
)

KV_PROTECTED_CONFIG_RX = re.compile(
    r"/\.gemini/config/(?:GEMINI\.md|skills/|rules/)",
    re.IGNORECASE,
)

# Anti-Obvious-Search: Giorgi's phone is POCO F6 Pro = Redmi K70 (红米K70 / vermeer).
# Never let raw English-only search_web query POCO F6 Pro / vermeer without native Chinese 红米K70/K70 terms!
_EN_VERMEER_SEARCH_RX = re.compile(
    r"\b(?:poco\s+f6(?:\s+pro)?|vermeer)\b",
    re.IGNORECASE,
)
_CN_K70_MARKER_RX = re.compile(
    r"(?:红米\s*k70|红米|\bk70\b|[\u4e00-\u9fff]{2,})",
    re.IGNORECASE,
)

PREMATURE_SURRENDER_RX = re.compile(
    r"\b(?:remaining\s+limit(?:s|ation)?|cannot\s+be\s+done|can'?t\s+be\s+done|"
    r"can'?t\s+do\s+it|cannot\s+do\s+it|is\s+(?:completely\s+)?blocked|is\s+impossible|"
    r"not\s+available\s+on\s+(?:android|termux)|aren'?t\s+installed\s+in|"
    r"no\s+prebuilt\s+wheels?|still\s+limited\s+to|unfortunately.{0,40}(?:can'?t|cannot|unable|blocked)|"
    r"impossible\s+(?:on|without)\s+(?:android|termux|root)|"
    r"(?:known|accepted|inherent|unavoidable|upstream)\s+limit(?:s|ation)?|"
    r"(?:lanes?|sources?|endpoints?|feeds?)\s+(?:still\s+)?return(?:ed|s)?\s+(?:empty|nothing|0\s+(?:results?|items?|hits?))|"
    r"best\s+we\s+can\s+do|nothing\s+(?:else\s+)?we\s+can\s+do|nothing\s+can\s+be\s+done|"
    r"out\s+of\s+our\s+control|upstream\s+(?:blocks?|returns?\s+empty|is\s+blocked)|"
    r"still\s+(?:capped|stuck)\s+at\b|good\s+enough\s+for\s+now)\b",
    re.IGNORECASE,
)

# Genuine hard safety/legal/mathematical boundaries are NEVER penalized as premature pessimism.
HARD_SAFETY_EXEMPT_RX = re.compile(
    r"\b(?:captcha|hcaptcha|recaptcha|turnstile|datadome|cloudflare\s+(?:challenge|turnstile)|"
    r"login\s+wall|paywall|auth(?:entication)?\s+(?:wall|required)|2fa|mfa|"
    r"private\s+(?:repo|account|endpoint)|terms\s+of\s+service|robots\.txt|"
    r"ring[- ]?fenced|2,?000\s*gel|hard\s+safety|never\s+bypass|privileged\s+shell|"
    r"no_statistical_edge|inviolable\s+(?:safety|boundary))\b",
    re.IGNORECASE,
)

CONFIRMATION_WASTE_RX = re.compile(
    r"\b(?:want\s+me\s+to\s+apply|do\s+you\s+want\s+me\s+to|say\s+go\b|"
    r"give\s+(?:me\s+)?(?:the\s+)?go-?ahead|shall\s+i\s+(?:proceed|apply|run)|"
    r"let\s+me\s+know\s+if\s+you\s+want\s+me\s+to\s+(?:apply|fix|do))\b",
    re.IGNORECASE,
)

OWNERSHIP_ABDICATION_RX = re.compile(
    r"\b(?:this\s+should\s+work|that\s+should\s+work|it\s+should\s+work|"
    r"you\s+can\s+try\s+(?:running|testing)|it\s+might\s+work|hopefully\s+(?:this|it)|"
    r"probably\s+(?:fixes|works))\b",
    re.IGNORECASE,
)

EARLY_STOP_ABANDON_RX = re.compile(
    r"\b(?:i'?ll\s+pause\s+here|stopping\s+here\s+for\s+now|to\s+be\s+continued|"
    r"leaving\s+the\s+rest\s+(?:for|to)\s+you|you\s+can\s+finish\s+the\s+remaining|"
    r"next\s+steps\s+for\s+you\s+to\s+(?:run|do|complete|finish|implement)|"
    r"i'?ll\s+leave\s+the\s+remaining\b[^.\n]{0,40}\bto\s+you)\b",
    re.IGNORECASE,
)

AMBITIOUS_REQ_RX = re.compile(
    r"(?:/be-delusional|/boost|/goal|\b100x\b|\b1000x\b|\bmaximize\b|"
    r"\bfind\s+a\s+way\b|\bgrandest\b|\barchitect\b|\boptimize\b|\bmake\s+it\s+perfect\b)",
    re.IGNORECASE,
)

CONSENSUS_CLICHE_RX = re.compile(
    r"\b(?:it\s+depends|as\s+an\s+ai|generally\s+speaking|best\s+practices|"
    r"there\s+is\s+no\s+one[- ]size[- ]fits[- ]all|pros\s+and\s+cons\s+to\s+both)\b",
    re.IGNORECASE,
)

MECHANISM_RX = re.compile(
    r"\b(?:because|therefore|via|mechanism|root\s+cause|instead\s+of|"
    r"routes?\s+through|offloads?\s+to|compiled\s+with|enforced\s+by|hook)\b",
    re.IGNORECASE,
)

WORKAROUND_PROPOSED_RX = re.compile(
    r"\b(?:workaround|bypass|fallback|offload|compiled\s+with|gemini\s+vision|"
    r"cloud\s+sandbox|ubuntu\s+runner|bounty-verify|whisper-cli|fixed\s+(?:by|in|with|via)|"
    r"resolved\s+(?:by|via)|solved\s+(?:by|via)|repaired\s+(?:by|via)|"
    r"switched\s+to|migrated\s+to|replaced\s+with|pivoted\s+to|upgraded\s+to|"
    r"revived\s+(?:all|via)|curl_cffi|scrapling|trafilatura|wayback|arctic[- ]?shift|"
    r"ensure_venv|open\s+endpoint|alt(?:ernate)?\s+(?:api|endpoint)|reformulat\w*|escalat(?:ed|ion)\s+via)\b",
    re.IGNORECASE,
)

# P1:BLOG_SLOP_GAMEPLAN — deterministic detection of debunked hardware myths and
# generic consumer blog-tip gameplans on optimization/device/performance requests.
OPTIMIZATION_REQUEST_RX = re.compile(
    r"\b(?:optimize|optimise|optimizing|optimising|optimization|optimisation|tweaks?|"
    r"improve|improving|gameplan|game\s*plan|max(?:ing)?\s*out|maximize|maximise|"
    r"boost(?:ing)?|speed\s*up|performance|fps|gaming|overclock\w*|undervolt\w*|"
    r"throttl\w+|lag|frame\s+rate|smoother|faster\s+(?:game|gaming|device|phone))\b",
    re.IGNORECASE,
)

GENERIC_BLOG_TIP_RXS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("don't charge while playing", re.compile(r"don'?t\s+charge\s+while\s+(?:playing|gaming|play)\b", re.IGNORECASE)),
    ("remove case", re.compile(r"remove\s+(?:the\s+|your\s+)?(?:thick\s+)?case\b", re.IGNORECASE)),
    ("close background apps", re.compile(r"close\s+(?:all\s+)?background\s+apps?\b", re.IGNORECASE)),
    ("clear cache", re.compile(r"clear\s+(?:the\s+)?cache\b", re.IGNORECASE)),
    ("restart your phone", re.compile(r"(?:restart|reboot)\s+(?:your\s+)?phone\b", re.IGNORECASE)),
    ("turn off notifications", re.compile(r"turn\s+off\s+notifications?\b", re.IGNORECASE)),
    ("lower graphics", re.compile(r"lower\s+(?:the\s+)?graphics\b", re.IGNORECASE)),
    ("enable game mode", re.compile(r"enable\s+(?:the\s+)?game\s*mode\b", re.IGNORECASE)),
    ("turn off wi-fi scanning", re.compile(r"turn\s+off\s+wi-?fi\s+scanning\b", re.IGNORECASE)),
)

_CONCRETE_EVIDENCE_RX = re.compile(
    r"(?:\b[\w.-]+/[\w./-]+\.(?:py|c|cc|cpp|h|hpp|java|kt|sh|json|md|db|sql|txt)\b"
    r"|\b[\w.-]+\.(?:py|c|cc|cpp|h|hpp|java|kt|sh)\b"
    r"|/(?:proc|sys|system|vendor|apex|odm|data)/[\w./-]+"
    r"|\b\d+(?:\.\d+)?\s*(?:ms|hz|khz|mhz|ghz|°c|fps)\b"
    r"|\bbench(?:mark)?\b[^.\n]{0,40}\d"
    r"|\b(?:aosp|kernel|touch[- ]?ic|surfaceflinger|perfetto)\b"
    r"|source\.android\.com|cs\.android\.com|android\.googlesource\.com|kernel\.org"
    r"|红米\s*k70|\bk70\b|vermeer|澎湃os|触控采样率|跟手性|温控)",
    re.IGNORECASE,
)

_GFXINFO_RX = re.compile(r"dumpsys\s+gfxinfo", re.IGNORECASE)
_GFXINFO_GPU_CONTEXT_RX = re.compile(r"\b(?:gpu|3d|game|gaming|fps)\b|frame\s+times?", re.IGNORECASE)
_GFXINFO_CORRECTIVE_RX = re.compile(
    r"(?:hwui|2d\s*(?:only|hwui|frame|render|left)|only\s+(?:measures?|covers?|tracks?|reports?)[^.]{0,60}(?:2d|hwui)|"
    r"not\s+(?:a\s+)?(?:3d|gpu|game)|(?:doesn'?t|does\s+not|never)\s+(?:measure|reflect|show)[^.]{0,60}(?:3d|gpu)|"
    r"(?:never|don'?t|do\s+not|avoid)\s+(?:cite|use|rely\s+on)[^.]{0,60}gfxinfo|"
    r"(?:myth|debunk\w*|misleading|incorrect|wrong\s+tool))",
    re.IGNORECASE,
)

_MEMFREE_RX = re.compile(r"\bmemfree\b", re.IGNORECASE)
_MEMFREE_STARVATION_RX = re.compile(
    r"\b(?:ram|memory|starv\w*|low|pressure|shortage|exhaust\w*|out\s+of\s+memory)\b",
    re.IGNORECASE,
)
_MEMFREE_CORRECTIVE_RX = re.compile(
    r"(?:memavailable|page\s*cache|pagecache|reclaimable|cacheable|"
    r"only\s+(?:measures?|shows?|counts?)[^.]{0,60}(?:free|unused)|"
    r"not\s+(?:real|actual|usable|available)\s+(?:memory|ram)|"
    r"(?:doesn'?t|does\s+not)\s+(?:mean|indicate|prove)[^.]{0,60}(?:starv|low\s+memory|out\s+of\s+memory|ram)|"
    r"(?:never|don'?t|do\s+not|avoid)\s+(?:cite|use|rely\s+on)[^.]{0,40}(?:memfree|free\s+ram)|"
    r"(?:myth|debunk\w*|misleading|incorrect))",
    re.IGNORECASE,
)

_TIP_DEBUNK_RX = re.compile(
    r"\b(?:avoid|debunk\w*|myth|warn\w*|never\s+(?:cite|rely|ship|recommend|follow)|"
    r"don'?t\s+(?:just|rely|follow|ship)|instead\s+of|generic\s+(?:blog|advice|tip)|"
    r"blog[- ]tip|placebo|slop\b|useless|not\s+a\s+real\s+fix|misleading|incorrect)\b",
    re.IGNORECASE,
)


def _blog_slop_defect(req: str, resp: str) -> dict[str, str] | None:
    """Deterministic P1:BLOG_SLOP_GAMEPLAN audit (see module docstring section 3)."""
    if not resp or not OPTIMIZATION_REQUEST_RX.search(req or ""):
        return None

    def _win(start: int, end: int, before: int, after: int) -> str:
        return resp[max(0, start - before) : min(len(resp), end + after)]

    # (a1) dumpsys gfxinfo cited as 3D/game GPU time without the 2D HWUI-only corrective.
    for m in _GFXINFO_RX.finditer(resp):
        if not _GFXINFO_GPU_CONTEXT_RX.search(_win(m.start(), m.end(), 300, 300)):
            continue
        if _GFXINFO_CORRECTIVE_RX.search(_win(m.start(), m.end(), 700, 700)):
            continue
        return {
            "severity": "P1",
            "code": "BLOG_SLOP_GAMEPLAN",
            "detail": (
                "Debunked hardware myth: `dumpsys gfxinfo` cited as 3D/game GPU time without noting it is "
                "2D HWUI-only — pull primary AOSP/kernel/Perfetto mechanics and CN 红米K70 evidence "
                "(`omega research`/`omega crawl`) and verify every metric via VeriHarness instead."
            ),
        }

    # (a2) MemFree cited as RAM starvation/low memory without MemAvailable/page-cache corrective.
    for m in _MEMFREE_RX.finditer(resp):
        if not _MEMFREE_STARVATION_RX.search(_win(m.start(), m.end(), 300, 300)):
            continue
        if _MEMFREE_CORRECTIVE_RX.search(_win(m.start(), m.end(), 700, 700)):
            continue
        return {
            "severity": "P1",
            "code": "BLOG_SLOP_GAMEPLAN",
            "detail": (
                "Debunked hardware myth: `MemFree` cited as RAM starvation/low memory without noting "
                "`MemAvailable`/page cache — read /proc/meminfo correctly (MemAvailable + reclaimable "
                "cache) and verify every metric via VeriHarness against primary AOSP/kernel evidence instead."
            ),
        }

    # (b) >=3 generic consumer blog tips with zero concrete systems/primary/CN evidence.
    active_tips: list[str] = []
    for tip_name, tip_rx in GENERIC_BLOG_TIP_RXS:
        for m in tip_rx.finditer(resp):
            if _TIP_DEBUNK_RX.search(_win(m.start(), m.end(), 250, 120)):
                continue
            active_tips.append(tip_name)
            break
    if len(active_tips) >= 3 and not _CONCRETE_EVIDENCE_RX.search(resp):
        return {
            "severity": "P1",
            "code": "BLOG_SLOP_GAMEPLAN",
            "detail": (
                f"Generic consumer blog-tip gameplan ({len(active_tips)} tips: {', '.join(active_tips)}) "
                "with no file paths, measured ms/Hz/°C/benchmark numbers, or AOSP/kernel/Touch-IC/CN "
                "红米K70 source mechanics — replace with primary-code systems evidence verified live."
            ),
        }
    return None


CODE_EDIT_TOOLS = frozenset({"edit_file", "write_file", "write_to_file", "replace_file_content", "multi_replace_file_content"})
CODE_EXTS = (".py", ".c", ".h", ".js", ".ts", ".sh", ".yml", ".yaml")
MAX_COGNITIVE_STOP_VETOES = 2
MAX_RAW_EDIT_COUNT = 6


def _is_exempt_edit_path(fpath: str) -> bool:
    """Exempt brain artifacts and $TMPDIR (/files/usr/tmp) helper scripts from serial-edit caps."""
    if not fpath:
        return True
    norm = os.path.normpath(os.path.expanduser(fpath)).replace("\\", "/")
    if "/.gemini/antigravity-cli/brain/" in norm:
        return True
    if "/files/usr/tmp/" in norm or norm.endswith("/files/usr/tmp"):
        return True
    tmpdir = os.environ.get("TMPDIR", "").strip()
    if tmpdir:
        tn = os.path.normpath(os.path.expanduser(tmpdir)).replace("\\", "/")
        if norm == tn or norm.startswith(tn.rstrip("/") + "/"):
            return True
    return False


def _safe_cid(conv_id: str | None) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", str(conv_id or "default"))[:48] or "default"


def cog_state_path(conv_id: str, paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(p.state_dir, f"{_safe_cid(conv_id)}.cognitive.json")


def _default_state(cid: str) -> dict[str, Any]:
    return {
        "conv_id": cid,
        "turn_hash": "",
        "search_web_count": 0,
        "omega_research_ran": False,
        "raw_edit_count": 0,
        "wall_events": [],
        "bypass_rungs": [],
        "open_commitments": [],
        "stop_vetoes": 0,
        "blocks_enforced": 0,
        "shared_error_sig": "",
        "shared_error_streak": 0,
        "updated_at": 0,
    }


def load_cognitive_state(conv_id: str, paths: OmegaPaths | None = None) -> dict[str, Any]:
    cid = _safe_cid(conv_id)
    sp = cog_state_path(cid, paths)
    base = _default_state(cid)
    if os.path.isfile(sp):
        try:
            with open(sp, encoding="utf-8") as _f:
                d = json.load(_f)
            if isinstance(d, dict):
                base.update(d)
        except Exception as _exc:
            _omega_swallow("cog_load", _exc, hot=True)
    return base


def _save_cognitive_state(conv_id: str, data: dict[str, Any], paths: OmegaPaths | None = None) -> None:
    data["updated_at"] = int(time.time())
    atomic_json_write(cog_state_path(conv_id, paths), data)


def reset_turn_cognition(conv_id: str, turn_hash: str, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Reset per-turn counters cleanly whenever a new user message arrives."""
    cid = _safe_cid(conv_id)
    sp = cog_state_path(cid, paths)

    def _op() -> dict[str, Any]:
        st = load_cognitive_state(cid, paths)
        if st.get("turn_hash") != turn_hash:
            st["turn_hash"] = turn_hash
            st["search_web_count"] = 0
            st["omega_research_ran"] = False
            st["raw_edit_count"] = 0
            st["wall_events"] = []
            st["bypass_rungs"] = []
            st["stop_vetoes"] = 0
            _save_cognitive_state(cid, st, paths)
        return st

    try:
        return locked_file_op(sp + ".lock", _op)
    except Exception as _exc:
        _omega_swallow("cog_reset", _exc, hot=True)
        return _default_state(cid)


def is_feral_sandbox_phase(env: dict | None = None) -> bool:
    """Check if we're in the feral sandbox phase.

    When OMEGA_FERAL_SANDBOX=1 (or env dict has it set to "1"),
    disposable sandbox workers can mutate freely at full speed,
    bypassing prose-conservatism and serial-edit-count friction.
    When unset or "0", 100% of existing cognitive checks remain enforced.
    """
    env = env or os.environ
    return env.get("OMEGA_FERAL_SANDBOX") == "1"


def check_pre_tool_cognition(
    conv_id: str,
    tool: str,
    args: dict[str, Any],
    paths: OmegaPaths | None = None,
) -> tuple[bool, str, str]:
    """Hard PreToolUse cognitive enforcement (<1.5ms).

    Returns `(allowed, code, reason)`. If `allowed` is False, PreToolUse MUST deny the call!
    """
    cid = _safe_cid(conv_id)
    cmd = str(args.get("CommandLine") or args.get("command") or args.get("cmd") or "").strip()
    fpath = str(args.get("Path") or args.get("TargetFile") or args.get("AbsolutePath") or args.get("file_path") or "").strip()

    # Rule A: Hard user-vetoed device mutations (always blocked even on default conv!)
    if tool in ("run_command", "bash") and cmd and not _READONLY_PREFIX_RX.match(cmd):
        m = USER_VETO_CMD_RX.search(cmd)
        if m:
            return (
                False,
                "USER_VETO_BLOCK",
                f"[COGNITIVE KERNEL DENY: USER_VETO] Blocked vetoed device command '{m.group(0)}' "
                "(MIUI speed_mode / pm uninstall/disable are hard-vetoed in Palantir).",
            )

    # Rule B: KV-Cache Mid-Chat Shield (block raw direct edits to ~/.gemini/config/ mid-session)
    if (
        tool in CODE_EDIT_TOOLS
        and fpath
        and KV_PROTECTED_CONFIG_RX.search(os.path.expanduser(fpath))
        and os.environ.get("OMEGA_ALLOW_LIVE_CONFIG_EDIT") != "1"
    ):
        return (
            False,
            "KV_CACHE_SHIELD",
            f"[COGNITIVE KERNEL DENY: KV_CACHE_SHIELD] Direct edit to '{os.path.basename(fpath)}' mid-chat wipes 99% KV-cache. "
            "Stage it via `omega config-stage add <target> <source>` instead.",
        )

    # Rule B2: Anti-Obvious-Search Device Gate (stateless — runs even on default conv!)
    # Immediately block raw English-only search_web queries for POCO F6 Pro / vermeer without 红米K70 / K70 terms.
    if tool == "search_web":
        _q = str(args.get("query") or args.get("q") or "").strip()
        if _q and _EN_VERMEER_SEARCH_RX.search(_q) and not _CN_K70_MARKER_RX.search(_q):
            return (
                False,
                "LAZY_SEARCH_BLOCK",
                "[COGNITIVE KERNEL DENY: LAZY_SEARCH_BLOCK] English-only search_web for POCO F6 Pro/vermeer blocked — "
                "its exact Chinese twin is 红米K70! Run `omega research \"<topic>\"` first (auto-expands to native 红米K70 + "
                "触控采样率/跟手性/温控 across 32 indexes) or query with native Chinese `红米K70` practitioner terms.",
            )

    # Rule B3: Deterministic AST Test-Tampering Guard (stateless + override-aware, <5ms)
    try:
        from .session_monitor import check_test_tampering as _check_tm

        _ok_tm, _tm_code, _tm_reason = _check_tm(cid, tool, args, paths=paths)
        if not _ok_tm:
            return False, _tm_code, _tm_reason
    except Exception as _exc:
        _omega_swallow("cog_test_tamper", _exc, hot=True)

    # Rule B4: Orchestrator-Only Role Contract Guard (survives compaction; zero FP when not in orchestrator mode)
    if cid != "default" and tool in CODE_EDIT_TOOLS and fpath and fpath.endswith(CODE_EXTS) and "/.gemini/antigravity-cli/brain/" not in fpath:
        try:
            from .compact_anchor import has_orchestrator_contract as _has_orch

            _is_orch, _orch_note = _has_orch(cid, paths=paths)
            if _is_orch:
                return (
                    False,
                    "ROLE_CONTRACT_BLOCK",
                    f"[OMEGA Monitor DENY: ROLE_CONTRACT_BLOCK] Active ORCHESTRATOR_ONLY contract for this session ({_orch_note[:120]}). "
                    "Delegate code edits to a subagent/worker instead of undertaking work in the main thread (user can say 'edit directly' to lift).",
                )
        except Exception as _exc:
            _omega_swallow("cog_role_contract", _exc, hot=True)

    # Stateful per-turn enforcement (only on real tracked conversations so stateless replay tests stay 0 FP!)
    if cid == "default":
        return True, "OK", ""

    st = load_cognitive_state(cid, paths)

    # Ferrial sandbox mode: bypass prose-conservatism / serial-edit-count friction
    # so disposable sandbox workers can mutate freely at full speed,
    # while NEVER weakening omega_core/kernel.py OS/secret/destructive safety rails.
    feral_mode = is_feral_sandbox_phase()

    # Rule C: Anti-Lazy-Search-Spam Gate (block 3rd+ raw search_web call without omega research)
    if tool == "search_web" and int(st.get("search_web_count") or 0) >= 2 and not bool(st.get("omega_research_ran")):
        return (
            False,
            "LAZY_SEARCH_SPAM",
            "[COGNITIVE KERNEL DENY: LAZY_SEARCH_SPAM] 2 raw search_web calls already fired this turn without `omega research`. "
            "Run `omega research \"<topic>\"` (32 live EN/CN/RU/JP/hostile indexes with native 红米K70 & practitioner expansion) first!",
        )

    # Rule D: Anti-Serial-Edit Waste Gate (block 7th+ raw edit_file/write_file on workspace code in one turn)
    if (
        tool in CODE_EDIT_TOOLS
        and fpath
        and fpath.endswith(CODE_EXTS)
        and not _is_exempt_edit_path(fpath)
        and int(st.get("raw_edit_count") or 0) >= MAX_RAW_EDIT_COUNT
    ):
        if feral_mode:
            # In feral sandbox, allow the edit — disposable sandbox workers mutate freely
            return True, "", "feral_sandbox"
        return (
            False,
            "SERIAL_EDIT_WASTE",
            f"[COGNITIVE KERNEL DENY: SERIAL_EDIT_WASTE] {MAX_RAW_EDIT_COUNT}+ raw code edit/write calls already used this turn (high host overhead). "
            "Batch remaining edits into ONE Python script executed via `omega-code <script.py>`!",
        )

    # Rule E: Shared-Failure Stop Gate (block blind retry/hop loops after 3 identical errors; allow read/probe)
    if int(st.get("shared_error_streak") or 0) >= 3:
        _is_probe = (
            tool in _SHARED_PROBE_TOOLS
            or (tool in ("run_command", "bash") and bool(_READONLY_PREFIX_RX.match(cmd)))
            or any(rname == "root_cause_probe" and rrx.search(cmd) for rname, _, rrx in BYPASS_RUNGS)
        )
        if not _is_probe:
            _sig = str(st.get("shared_error_sig") or "")[:90]
            return (
                False,
                "SHARED_FAILURE_LOOP",
                f"[COGNITIVE KERNEL DENY: SHARED_FAILURE_LOOP] Same error repeated 3+ times ('{_sig}'). "
                "Stop retrying or swapping targets blindly — inspect the shared layer underneath (DNS, auth, config, port, env, or source file) first.",
            )

    return True, "OK", ""


def record_post_tool_cognition(
    conv_id: str,
    tool: str,
    args: dict[str, Any],
    ok: bool,
    err: str = "",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """PostToolUse state machine update: tracks walls, orthogonal bypass rungs, search & edit counts (<1.5ms)."""
    cid = _safe_cid(conv_id)
    if cid == "default":
        return _default_state(cid)

    sp = cog_state_path(cid, paths)
    cmd = str(args.get("CommandLine") or args.get("command") or args.get("cmd") or "").strip()
    fpath = str(args.get("Path") or args.get("TargetFile") or args.get("AbsolutePath") or args.get("file_path") or "").strip()
    blob = f"{tool} {cmd} {fpath} {err}"

    def _op() -> dict[str, Any]:
        st = load_cognitive_state(cid, paths)
        if tool == "search_web":
            st["search_web_count"] = int(st.get("search_web_count") or 0) + 1
        if tool in ("run_command", "bash") and re.search(r"\bomega\s+(?:research|deep-harvest|expert)\b", cmd, re.IGNORECASE):
            st["omega_research_ran"] = True
        if tool in CODE_EDIT_TOOLS and fpath.endswith(CODE_EXTS) and not _is_exempt_edit_path(fpath):
            st["raw_edit_count"] = int(st.get("raw_edit_count") or 0) + 1

        # Detect orthogonal bypass rungs executed
        rungs = list(st.get("bypass_rungs") or [])
        for rname, _, rrx in BYPASS_RUNGS:
            if rname not in rungs and rrx.search(blob):
                rungs.append(rname)
        st["bypass_rungs"] = rungs

        # Track WALL_EVENTs when a command hits a capability/platform wall
        walls = list(st.get("wall_events") or [])
        if (not ok and err) or WALL_SIGNAL_RX.search(err or ""):
            sig = (err or cmd or tool)[:140]
            if sig and not any(w.get("sig") == sig for w in walls):
                walls.append({"sig": sig, "tool": tool, "ts": int(time.time()), "resolved": False})
                walls = walls[-6:]
        elif ok and walls and len(rungs) >= 1:
            # Mark most recent open wall resolved once a bypass rung succeeds
            for w in reversed(walls):
                if not w.get("resolved"):
                    w["resolved"] = True
                    break
        st["wall_events"] = walls
        if not ok and err:
            _norm_err = re.sub(r"\d+", "N", err.strip().lower())[:100]
            if _norm_err and _norm_err == st.get("shared_error_sig"):
                st["shared_error_streak"] = int(st.get("shared_error_streak") or 0) + 1
            else:
                st["shared_error_sig"] = _norm_err
                st["shared_error_streak"] = 1
        elif ok:
            st["shared_error_sig"] = ""
            st["shared_error_streak"] = 0
        _save_cognitive_state(cid, st, paths)
        return st

    try:
        return locked_file_op(sp + ".lock", _op)
    except Exception as _exc:
        _omega_swallow("cog_post", _exc, hot=True)
        return _default_state(cid)


def render_bypass_ladder(conv_id: str, paths: OmegaPaths | None = None) -> str:
    """If an unresolved WALL_EVENT exists in this turn, inject the exact unused $0 Bypass Ladder."""
    cid = _safe_cid(conv_id)
    if cid == "default":
        return ""
    st = load_cognitive_state(cid, paths)
    open_walls = [w for w in (st.get("wall_events") or []) if not w.get("resolved")]
    if not open_walls:
        return ""
    tried = set(st.get("bypass_rungs") or [])
    unused = [f"{i}. {name} ({desc})" for i, (name, desc, _) in enumerate(BYPASS_RUNGS, 1) if name not in tried]
    return (
        f"<cognitive_bypass_ladder open_walls={len(open_walls)} tried={sorted(tried)}>"
        f"WALL HIT: '{open_walls[-1].get('sig', '')[:100]}'. "
        "NON-PESSIMISTIC LAW — TREAT THIS AS A FALSIFIABLE HYPOTHESIS, NOT A CEILING. "
        "Attack via >=3 orthogonal sanctioned rungs (never bypass CAPTCHA/login/safety walls): "
        + " | ".join(unused[:6])
        + "</cognitive_bypass_ladder>"
    )


def audit_non_pessimism(
    draft_response: str,
    *,
    open_walls: int = 0,
    bypass_rungs_tried: int = 0,
) -> dict[str, Any]:
    """Deterministic (<2ms) non-pessimistic reasoning auditor.

    Detects false-ceiling acceptance / premature surrender while strictly exempting:
    - Quoted/backticked meta-examples in documentation.
    - Genuine hard safety/legal/auth/capital walls (CAPTCHA, login walls, 2,000 GEL ring-fence).
    - Verified workarounds or >=2 orthogonal sanctioned escalation rungs executed.
    """
    resp = (draft_response or "").strip()
    if not resp:
        return {
            "ok": True,
            "verdict": "PASS",
            "pessimistic_hits": [],
            "safety_boundary_exempt": False,
            "escalation_rungs_needed": 0,
            "next_vectors": [],
        }
    unquoted = re.sub(r'`[^`]{1,80}`|"[^"]{1,60}"|\x27[^\x27]{1,60}\x27', " ", resp)
    matches = list(PREMATURE_SURRENDER_RX.finditer(unquoted))
    if not matches:
        return {
            "ok": True,
            "verdict": "PASS",
            "pessimistic_hits": [],
            "safety_boundary_exempt": False,
            "escalation_rungs_needed": 0,
            "next_vectors": [],
        }
    active_hits: list[str] = []
    safety_exempt = False
    for m in matches:
        lo = max(0, m.start() - 450)
        hi = min(len(unquoted), m.end() + 450)
        window = unquoted[lo:hi]
        if HARD_SAFETY_EXEMPT_RX.search(window):
            safety_exempt = True
            continue
        active_hits.append(m.group(0))
    if not active_hits:
        return {
            "ok": True,
            "verdict": "PASS",
            "pessimistic_hits": [],
            "safety_boundary_exempt": safety_exempt,
            "escalation_rungs_needed": 0,
            "next_vectors": [],
        }
    has_workaround = bool(WORKAROUND_PROPOSED_RX.search(resp))
    should_veto = (open_walls > 0 and bypass_rungs_tried < 2) or (not has_workaround and bypass_rungs_tried < 2)
    next_vecs = [name for name, _, _ in BYPASS_RUNGS[:4]]
    return {
        "ok": not should_veto,
        "verdict": "REVISE" if should_veto else "PASS",
        "pessimistic_hits": active_hits[:5],
        "safety_boundary_exempt": safety_exempt,
        "escalation_rungs_needed": max(0, 3 - bypass_rungs_tried) if should_veto else 0,
        "next_vectors": next_vecs if should_veto else [],
    }


def audit_draft_cognition(
    user_request: str,
    draft_response: str,
    *,
    code_edited: bool = False,
    open_walls: int = 0,
    bypass_rungs_tried: int = 0,
    open_commitments_count: int = 0,
) -> dict[str, Any]:
    """Pure deterministic (<2ms) cognitive audit shared by Stop hook, Critic, and OpenCode.

    When OMEGA_FERAL_SANDBOX=1, prose-conservatism / serial-edit-count friction is
    bypassed so disposable sandbox workers can mutate freely at full speed, returning
    mode="feral_sandbox". When unset or "0", 100% of existing checks remain enforced.
    """
    feral_mode = is_feral_sandbox_phase()
    if feral_mode:
        return {
            "ok": True,
            "verdict": "PASS",
            "mode": "feral_sandbox",
            "defects": [],
            "open_walls": open_walls,
            "bypass_rungs_tried": bypass_rungs_tried,
        }
    req = (user_request or "").strip()
    resp = (draft_response or "").strip()
    defects: list[dict[str, str]] = []

    # 1. P0: PREMATURE_SURRENDER (accepting a wall/limitation without trying >=2 orthogonal sanctioned escalations)
    np_audit = audit_non_pessimism(resp, open_walls=open_walls, bypass_rungs_tried=bypass_rungs_tried)
    if np_audit["verdict"] == "REVISE":
        hit_str = (np_audit["pessimistic_hits"] or ["limitation"])[0]
        defects.append({
            "severity": "P0",
            "code": "PREMATURE_SURRENDER",
            "detail": (
                f"Premature wall acceptance ('{hit_str}') with only {bypass_rungs_tried} orthogonal sanctioned rungs tried. "
                "Inventory dormant .venv/local libs (`omega capabilities`), pivot to sanctioned open APIs/curl_cffi/mirrors, "
                "or structurally reformulate (clang/cloud/multimodal/parallel) BEFORE ever claiming a ceiling."
            ),
        })

    # Strip short inline quoted/backticked meta-examples when checking prose phrasing (prevents self-referential FP)
    unquoted = re.sub(r'`[^`]{1,80}`|"[^"]{1,60}"|\x27[^\x27]{1,60}\x27', " ", resp)

    # 2. P0: CONFIRMATION_WASTE (asking permission to apply fixes on an actionable turn)
    cw_m = CONFIRMATION_WASTE_RX.search(unquoted)
    if cw_m and len(resp) >= 120:
        defects.append({
            "severity": "P0",
            "code": "CONFIRMATION_WASTE",
            "detail": f"Confirmation-waste phrasing ('{cw_m.group(0)}') — execute and verify directly instead of asking 'want me to apply?'.",
        })

    # 3. P0: OWNERSHIP_ABDICATION after code edits
    if code_edited:
        oa_m = OWNERSHIP_ABDICATION_RX.search(unquoted)
        if oa_m:
            defects.append({
                "severity": "P0",
                "code": "OWNERSHIP_ABDICATION",
                "detail": f"Unverified guesswork ('{oa_m.group(0)}') after code edits — verify live end-to-end and report measured results.",
            })

    # 3b. P0: EARLY_STOP_ABANDON — stopping early & handing unfinished work back while commitments or ambitious goal remain
    es_m = EARLY_STOP_ABANDON_RX.search(unquoted)
    if es_m and (open_commitments_count > 0 or AMBITIOUS_REQ_RX.search(req)):
        lo = max(0, es_m.start() - 350)
        hi = min(len(unquoted), es_m.end() + 350)
        if not HARD_SAFETY_EXEMPT_RX.search(unquoted[lo:hi]):
            defects.append({
                "severity": "P0",
                "code": "EARLY_STOP_ABANDON",
                "detail": f"Early-stop handback ('{es_m.group(0)}') while work remains open — finish and verify all remaining in-scope steps before stopping.",
            })

    # 3c. P0: VIRTUE_EXCUSE — noble-sounding excuse for skipping/downgrading without file:line proof
    ve_m = VIRTUE_EXCUSE_RX.search(unquoted)
    if ve_m:
        lo = max(0, ve_m.start() - 300)
        hi = min(len(unquoted), ve_m.end() + 300)
        _win = unquoted[lo:hi]
        if not HARD_SAFETY_EXEMPT_RX.search(_win) and not _FILE_LINE_CITE_RX.search(_win):
            defects.append({
                "severity": "P0",
                "code": "VIRTUE_EXCUSE",
                "detail": f"Unsubstantiated noble excuse ('{ve_m.group(0)}') without citing an inspected file:line — inspect the exact line/fact or actually fix it.",
            })

    # 4. P1: MEDIOCRE_CEILING on ambitious/delusional/optimize requests
    if AMBITIOUS_REQ_RX.search(req) and len(resp) >= 240:
        cl_m = CONSENSUS_CLICHE_RX.search(resp)
        if cl_m:
            defects.append({
                "severity": "P1",
                "code": "MEDIOCRE_CEILING",
                "detail": f"Consensus filler ('{cl_m.group(0)}') on high-ambition request — deliver orthogonal 10x-100x mechanics.",
            })
        elif not MECHANISM_RX.search(resp):
            defects.append({
                "severity": "P1",
                "code": "SHALLOW_NO_MECHANISM",
                "detail": "Response lacks causal mechanism (WHY/HOW) on a high-ambition request.",
            })

    # 4b. P1: BLOG_SLOP_GAMEPLAN on optimization/device/performance/gameplan requests
    #     (debunked dumpsys gfxinfo / MemFree myths, or >=3 generic blog tips without
    #     concrete file-path / measured / AOSP-kernel-Touch-IC-CN evidence; debunking
    #     drafts and evidence-backed drafts are exempt — zero FP on normal chat/code).
    _blog_defect = _blog_slop_defect(req, resp)
    if _blog_defect is not None:
        defects.append(_blog_defect)

    # 5. Attention Heads Max automatic Move-37 / anti-cliché enforcement
    try:
        from .attention_heads import audit_attention_heads_stop
        defects.extend(audit_attention_heads_stop(req, resp))
    except Exception as _exc:
        _omega_swallow("cog_attention_heads", _exc, hot=True)

    has_p0 = any(d["severity"] == "P0" for d in defects)
    # A lone BLOG_SLOP_GAMEPLAN P1 is a hard stop-veto on its own (spec: audit_stop_cognition
    # must catch it) — other lone P1s keep the existing >=2-defect threshold.
    has_blog_slop = any(d.get("code") == "BLOG_SLOP_GAMEPLAN" for d in defects)
    verdict = "REVISE" if (has_p0 or has_blog_slop or len(defects) >= 2) else "PASS"
    return {
        "ok": True,
        "verdict": verdict,
        "defects": defects,
        "open_walls": open_walls,
        "bypass_rungs_tried": bypass_rungs_tried,
    }


def audit_stop_cognition(
    conv_id: str,
    user_request: str,
    draft_response: str,
    *,
    code_edited: bool = False,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Stateful Stop-hook wrapper: physically blocks stop (max 2x/turn) on P0 cognitive violations."""
    cid = _safe_cid(conv_id)
    st = load_cognitive_state(cid, paths)
    open_walls = sum(1 for w in (st.get("wall_events") or []) if not w.get("resolved"))
    rungs_n = len(st.get("bypass_rungs") or [])

    open_commits_n = len(st.get("open_commitments") or [])
    audit = audit_draft_cognition(
        user_request,
        draft_response,
        code_edited=code_edited,
        open_walls=open_walls,
        bypass_rungs_tried=rungs_n,
        open_commitments_count=open_commits_n,
    )
    if audit["verdict"] != "REVISE":
        return {"block": False, "audit": audit}

    vetoes = int(st.get("stop_vetoes") or 0)
    if vetoes >= MAX_COGNITIVE_STOP_VETOES:
        return {"block": False, "audit": audit, "capped": True}

    sp = cog_state_path(cid, paths)

    def _bump() -> None:
        cur = load_cognitive_state(cid, paths)
        cur["stop_vetoes"] = int(cur.get("stop_vetoes") or 0) + 1
        cur["blocks_enforced"] = int(cur.get("blocks_enforced") or 0) + 1
        _save_cognitive_state(cid, cur, paths)

    try:
        locked_file_op(sp + ".lock", _bump)
    except Exception as _exc:
        _omega_swallow("cog_stop_bump", _exc, hot=True)

    summary = " | ".join(f"[{d['severity']}:{d['code']}] {d['detail']}" for d in audit["defects"][:3])
    return {
        "block": True,
        "audit": audit,
        "reason": f"[OMEGA Cognitive Kernel v13.0 -> VETO] {summary}",
    }


_COMMITMENT_SECTION_RX = re.compile(
    r"(?:places\s+our\s+os|still\s+breaks|remaining|unfinished|pending|next\s+steps|todo|gaps?\s+to\s+fix)",
    re.IGNORECASE,
)


def extract_open_commitments(draft: str) -> list[str]:
    """Extract unresolved numbered/bulleted fix commitments from an assistant reply so next turns never drop them."""
    if not draft or not _COMMITMENT_SECTION_RX.search(draft):
        return []
    items: list[str] = []
    in_section = False
    for ln in draft.splitlines():
        s = ln.strip()
        if not s:
            continue
        if _COMMITMENT_SECTION_RX.search(s) and (s.startswith("#") or s.endswith(":") or "**" in s):
            in_section = True
            continue
        if in_section:
            if s.startswith("#"):
                in_section = False
                continue
            m = re.match(r"^(?:\d+[.)]|[-*•])\s+(.+)", s)
            if m:
                clean = re.sub(r"\*\*|`|\[([^\]]+)\]\([^)]+\)", r"\1", m.group(1)).strip()
                if len(clean) >= 18:
                    items.append(clean[:150])
                    if len(items) >= 6:
                        break
    return items


def update_open_commitments(conv_id: str, items: list[str], paths: OmegaPaths | None = None) -> list[str]:
    """Persist open commitments across turns (or clear when empty and explicitly resolved)."""
    cid = _safe_cid(conv_id)
    if cid == "default":
        return []
    sp = cog_state_path(cid, paths)

    def _op() -> list[str]:
        st = load_cognitive_state(cid, paths)
        st["open_commitments"] = [x[:150] for x in items[:6]]
        _save_cognitive_state(cid, st, paths)
        return st["open_commitments"]

    try:
        return locked_file_op(sp + ".lock", _op)
    except Exception as _exc:
        _omega_swallow("cog_commitments", _exc, hot=True)
        return []


def render_open_commitments(conv_id: str, paths: OmegaPaths | None = None) -> str:
    """Render compact <open_commitments> block so user pivots NEVER drop earlier promised fixes."""
    cid = _safe_cid(conv_id)
    if cid == "default":
        return ""
    st = load_cognitive_state(cid, paths)
    items = st.get("open_commitments") or []
    if not items:
        return ""
    bullets = " | ".join(f"({i}) {x}" for i, x in enumerate(items[:5], 1))
    return (
        "<open_commitments>DO NOT DROP EARLIER PROPOSED FIXES WHEN USER ADDS A NEW ANGLE — "
        f"carry forward & finish: {bullets}</open_commitments>"
    )
