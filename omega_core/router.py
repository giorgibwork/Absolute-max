"""Natural-Language Intent Auto-Router & KV-Cache-Safe JIT Hydrator (OMEGA APEX v9.0).

Design invariants:
1. Lossless Post-Compact Anchor Restore ALWAYS runs BEFORE user-input dedup, so mid-turn
   compaction (same `lastUserInput`, new `CHECKPOINT` step) NEVER gets skipped!
2. Implicit KV-Cache Hygiene (Gemini 4 Neon 95% cache discount):
   - Injects each intent directive, memory key, and forged skill AT MOST ONCE per
     conversation compaction window (tracked in `<conv_id>_router.json` with flock).
   - Tight, high-signal intent regexes (never spams common dev nouns like "bug"/"current").
   - Never truncates directives mid-command; caps cleanly at top 2 whole directives.
   - Infers `task_family` so JIT hydration honors Scoped-ORC domain isolation.
3. Universal Instant-Expert & Independent Skeptical Critic Auto-Routing:
   - Automatically surfaces `omega expert "<topic>"` & `omega critic` / `omega-prosecutor`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from typing import Any

from omega_core.errors import swallow as _omega_swallow

from . import (
    R2_WORKSPACE,
    OmegaPaths,
    atomic_json_write,
    depth_gate,
    ensure_dirs,
    get_paths,
    locked_file_op,
    safe_fts_query,
    self_model,
    strip_expansion_blocks,
    synthesis_ledger,
    tokenize_multilingual,
)
from .compact_anchor import maybe_post_compact_message
from .memory import KnowledgeFabric
from .tool_manifest import get_live_tool_manifest

# Synonym bridge + task_family inference so everyday speech hits exact vault keys & respects Scoped-ORC
JIT_SYNONYMS: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"\b(?:phone|poco|f6|k70|vermeer|roblox|touch|fps|hyperos|adb|ladb|shizuku|axmanager)\b|红米|澎湃|触控|温控", re.IGNORECASE), "vermeer", "vermeer"),
    (re.compile(r"\b(?:tsb|saitama|claw|dash|combo)\b", re.IGNORECASE), "saitama", "vermeer"),
    (re.compile(r"\b(?:money|bet|odds|kelly|polygon|usdc|cashout|binance|bank|gel|polymarket)\b", re.IGNORECASE), "polymarket", "finance"),
    (re.compile(r"\b(?:bounty|bounties|pr|issue|github\s+earn|superteam|cashflow|lari|10000\s*gel|freelance)\b", re.IGNORECASE), "cashflow", "finance"),
    (re.compile(r"\b(?:gym|workout|armwrestl\w*|pronation|hook|cable|protein|diet|steps|weight)\b", re.IGNORECASE), "armwrestling", "life"),
    (re.compile(r"\b(?:uk|ielts|lydia|travel|marriage|visa)\b", re.IGNORECASE), "active_goals", "life"),
    (re.compile(r"\b(?:mcp|bridge|tunnl|termux)\b", re.IGNORECASE), "tunnl", "os"),
    (re.compile(r"\b(?:backup|vault|drive|restore|cloud|google\s+pro|round\s+sync)\b", re.IGNORECASE), "backup", "os"),
    (re.compile(r"\b(?:omega|os|harness|kernel|jury|non[- ]?consensus|codegraph|neon|kv[- ]?cache|critic)\b", re.IGNORECASE), "repos", "os"),
    (re.compile(r"\b(?:fix\b|patch|refactor|implement|build|code|coding|pytest|unit\s+test|debug\b)\b", re.IGNORECASE), "coding", "coding"),
    (re.compile(r"\b(?:research\b|study|primary\s+source|paper|academic|literature)\b", re.IGNORECASE), "research", "research"),
]

JIT_STOP = {"the", "and", "for", "with", "what", "how", "can", "you", "our", "this", "that", "from", "have", "about", "just", "make", "need", "want"}

HANDOFF_RX = re.compile(r"\b(?:handoff|wrap\s+up\s+for\s+new\s+chat|session\s+handoff|prepare\s+new\s+chat)\b", re.IGNORECASE)
CRAWL_RX = re.compile(r"\b(?:scrape|bulk\s+crawl|mass\s+scrape|500\+\s+pages|youtube\s+transcript|transcript\s+of)\b", re.IGNORECASE)
CODEGRAPH_RX = re.compile(r"\b(?:codegraph|call\s+graph|who\s+calls|find\s+callers|where\s+is\s+\w+\s+defined)\b", re.IGNORECASE)
FEED_RX = re.compile(r"\b(?:x\s+feed|twitter\s+feed|ai\s+news|daily\s+pulse|ai\s+pulse|latest\s+ai\s+news|smol\s+ai)\b", re.IGNORECASE)
EXPERT_RX = re.compile(
    r"\b(?:become\s+an\s+expert|expert\s+(?:at|on|in|brief|playbook)|master\s+this|teach\s+me\s+(?:everything|deeply)|"
    r"shizuku|axmanager|armwrestl\w*\s+(?:split|program|protocol|biomechanics)|tweak(?:ing)?\s+my\s+phone)\b",
    re.IGNORECASE,
)
CRITIC_RX = re.compile(
    r"\b(?:skeptical\s+critic|red[- ]?team\s+(?:this|our)|critique\s+(?:this|your|the)\s+(?:answer|work|plan|code)|"
    r"separate\s+critic|independent\s+critic|hostile\s+audit)\b",
    re.IGNORECASE,
)

# Tightened research regexes (eliminates per-turn spam on common dev words like "current"/"compare"/"bug"/"error")
DEEP_RESEARCH_RX = re.compile(
    r"\b(?:deep\s+research|dig\s+deep|full\s+breakdown|investigate\s+deeply|absolute\s+ceiling|eye\s+of\s+god|research\s+everything|comprehensive\s+research|hyperresearch|alien\s+space|non[- ]consensus\s+research)\b",
    re.IGNORECASE,
)
FAST_RESEARCH_RX = re.compile(
    r"\b(?:research\b|look\s+up\s+online|check\s+online|search\s+online|what'?s\s+new\s+in|release\s+date\s+of|current\s+price\s+of)\b",
    re.IGNORECASE,
)
MISSION_RX = re.compile(
    r"\b(?:start\s+a\s+mission|new\s+mission|track\s+this\s+mission|multi[- ]step\s+project|keep\s+track\s+of\s+this\s+project)\b",
    re.IGNORECASE,
)
STATUS_RX = re.compile(
    r"\b(?:how\s+are\s+our\s+tools|check\s+system\s+status|system\s+health|omega\s+dashboard|pending\s+approvals)\b",
    re.IGNORECASE,
)
OBSIDIAN_RX = re.compile(
    r"\b(?:obsidian\s+sync|sync\s+my\s+(?:vault|notes)|update\s+my\s+vault|inbox\s+notes|rebuild\s+knowledge\s+graph)\b",
    re.IGNORECASE,
)
DREAM_RX = re.compile(
    r"\b(?:run\s+dreaming|consolidate\s+memory|dream\s+pass|cluster\s+failures)\b",
    re.IGNORECASE,
)
MCP_MODE_RX = re.compile(
    r"\b(?:light\s+mcp\s+mode|ultra\s+light\s+mode|full\s+mcp\s+mode|toggle\s+mcp)\b",
    re.IGNORECASE,
)
DEBUG_RX = re.compile(
    r"\b(?:debug\s+protocol|reproduce\s+this\s+crash|root[- ]cause\s+this|502\s+error|503\s+error)\b",
    re.IGNORECASE,
)
CODING_RX = re.compile(r"\b(?:build|fix|refactor|implement|code|coding|develop|patch)\b", re.IGNORECASE)
APEX_STRATEGY_RX = re.compile(
    r"\b(?:strategy|strategic|contrarian|move\s*37|monetize|money|business|clients?|deals?|decide|decision|apex|sniper|revenue|profit)\b",
    re.IGNORECASE,
)
OM_MEMORY_RX = re.compile(
    r"\b(?:remember|what\s+did\s+we\s+decide|past\s+context|scroll|mind\s+mirror|history|earlier)\b",
    re.IGNORECASE,
)
PERSIST_RX = re.compile(
    r"\b(?:persistent\s+mode|keep\s+going\s+until|autonomous|don'?t\s+stop\s+until|do\s+not\s+stop\s+until|persist(?:ent)?\s+mode)\b",
    re.IGNORECASE,
)
COMPACT_RX = re.compile(
    r"(?:^|\s)/compact\b|\b(?:compact\s+(?:this\s+chat|now)|run\s+compact|do\s+compact)\b",
    re.IGNORECASE,
)
ANDROID_UID2000_RX = re.compile(
    r"\b(?:shizuku\w*|axman\w*|rish|axsh|velocity\s*tracker|lsq2|touch\s+latency|multi[- ]touch|optimize\s+my\s+phone|tweak\s+my\s+phone|hyperos|roblox\s+tsb)\b",
    re.IGNORECASE,
)

# 1000x always-on bar (<240 chars): root-cause architecture, zero hidden
# failures/rate-limit waste, bash free-first compute, unmocked live proof.
OMEGA_1000X_BAR = (
    "<omega_1000x_bar>1000x: root-cause architecture, zero hidden failures or "
    "rate-limit waste; bash free-first compute (Decision-2 / Muse Ember / "
    "Gemini REST); unmocked live proof.</omega_1000x_bar>"
)

_ANCHOR_MARKERS = (
    "[Omega Lossless Anchor",
    "[Omega Goal State",
    "<omega_goal_contract",
    "<omega_tools",
    "<omega_drift_monitor",
    "<omega_auto_intent",
    "<omega_auto_error",
    "<depth_contract",
    "<attention_heads_max",
    "<vibe_frustration_halt",
    "<quota_floor_guard",
    "<self_heal_alert",
    "<omega_1000x_bar>",
    "<omega_prism",
    "<omega_anticipate",
    "<omega_maximize",
)


def _is_anchor_part(part: str, flagged_anchor: bool = False) -> bool:
    """True when a part is exempt from the 2800-char mirror eviction + dedup."""
    return bool(flagged_anchor) or any(m in part for m in _ANCHOR_MARKERS)


KV_WATCHED_CONFIGS = (
    "~/.gemini/config/GEMINI.md",
    "~/.gemini/config/hooks.json",
    "~/.gemini/config/rules/deep-research.md",
    "~/.gemini/config/rules/skeptical-critic.md",
    "~/.gemini/config/rules/gemini-orchestration.md",
    "~/.config/opencode/AGENTS.md",
    "~/.config/opencode/opencode.json",
)


def _config_drift_warning(st: dict[str, Any]) -> str:
    """Warn once when config files mutate mid-conversation (each reset wipes the KV prefix)."""
    snap: dict[str, float] = st.get("cfg_mtimes") or {}
    changed: list[str] = []
    cur: dict[str, float] = {}
    for raw in KV_WATCHED_CONFIGS:
        path = os.path.expanduser(raw)
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            continue
        cur[path] = mtime
        prev = snap.get(path)
        if prev is not None and mtime > prev:
            changed.append(os.path.basename(path))
    st["cfg_mtimes"] = cur
    if changed:
        return (
            "[Omega->KV] WARNING: config changed mid-chat ("
            + ", ".join(changed[:4])
            + ") - this resets the cached prefix. Stage config/skill edits with `omega config-stage` at session end."
        )
    return ""


def _kv_switch_warning(conv_id: str, st: dict[str, Any], *, transcript_path: str = "") -> str:
    """Byte-cursor check: warn whenever transcript shows a mid-chat model switch."""
    tfile = transcript_path or os.path.expanduser(
        f"~/.gemini/antigravity-cli/brain/{conv_id}/.system_generated/logs/transcript.jsonl"
    )
    if not tfile or not os.path.isfile(tfile):
        return ""
    try:
        size = os.path.getsize(tfile)
        offset = int(st.get("kv_transcript_offset") or 0)
        seen_models: set[str] = set(st.get("kv_models_seen") or [])
        warned_models: set[str] = set(st.get("kv_warned_models") or [])
        if size < offset:
            offset = 0
            seen_models = set()
            warned_models = set()
        if size > offset:
            read_from = max(offset, size - 400_000) if offset == 0 else offset
            with open(tfile, "rb") as f:
                f.seek(read_from)
                delta = f.read().decode("utf-8", "ignore")
                new_pos = f.tell()
            seen_models.update(re.findall(r'"model"\s*:\s*"([^"]+)"', delta))
            st["kv_transcript_offset"] = new_pos
            st["kv_models_seen"] = sorted(seen_models)
        st["kv_checked"] = True
        if len(seen_models) > 1 and seen_models != warned_models:
            st["kv_warned_models"] = sorted(seen_models)
            return (
                "[Omega->KV] WARNING: mid-chat model switch detected ("
                + ", ".join(sorted(seen_models)[:4])
                + ") - each switch wipes KV cache to 0%. Pin ONE model/effort for the session."
            )
    except OSError:
        return ""
    return ""

_EXOCORTEX_CACHE: dict[str, Any] = {}


def _load_exocortex_sibling(name: str):
    """Load exocortex/<name>.py by path (cached); None when unavailable."""
    if name in _EXOCORTEX_CACHE:
        return _EXOCORTEX_CACHE[name]
    module = None
    try:
        import importlib.util

        here = os.path.dirname(os.path.abspath(__file__))
        sibling = os.path.join(os.path.dirname(here), "exocortex", f"{name}.py")
        if os.path.isfile(sibling):
            mod_name = f"_router_exo_{name}"
            spec = importlib.util.spec_from_file_location(mod_name, sibling)
            if spec is not None and spec.loader is not None:
                module = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = module
                spec.loader.exec_module(module)
    except Exception as _exc:
        _omega_swallow(f"router_load_{name}", _exc, hot=True)
        module = None
    _EXOCORTEX_CACHE[name] = module
    return module


def _om_guard_ok() -> bool:
    """Same isolation guard as live_mind_mirror: skip in temp OMEGA_HOME tests."""
    return bool(
        os.environ.get("OMEGA_SHARED_ROOT")
        or os.environ.get("OMEGA_QUEUE")
        or not os.environ.get("OMEGA_HOME")
    )


def _live_background_ok(p: OmegaPaths) -> bool:
    """Live /sdcard mirrors only on the real ~/.antigem/state — never custom OmegaPaths."""
    return bool(
        not os.environ.get("OMEGA_HOME")
        and os.path.abspath(p.state_dir) == os.path.abspath(os.path.expanduser('~/.antigem/state'))
    )


def classify_user_intent(user_input: str) -> list[dict[str, str]]:
    """Map natural everyday phrasing to crisp, zero-bloat internal OMEGA directives."""
    txt = (user_input or "").strip()
    if not txt:
        return []

    routes: list[dict[str, str]] = []
    if DEEP_RESEARCH_RX.search(txt):
        routes.append({
            "intent": "DEEP_RESEARCH",
            "directive": (
                "[Omega->DEEP] Anti-Obvious-Search Gate: run `omega research \"<topic>\"` FIRST "
                "(32 live EN/CN/RU/JP/Academic/Hostile indexes with native CN/RU practitioner expansion; "
                "device truth: POCO F6 Pro = Redmi K70 / 红米K70 / vermeer -> 澎湃OS/触控采样率/跟手性/温控). "
                "NEVER spam obvious English `search_web` (`site:source.android.com`, generic `\"POCO F6 Pro\"`); cap `search_web` <=2 gap-fills. "
                "Connected stack: `omega mem vault-recall` -> `omega research` (HyperResearch 8-source scholar + pre-RRF syndication audit + curl_cffi/Scrapling stealth fetch + negative constraints) -> `omega non-consensus` (Move-37 + Alien Space) -> Decision-2 citation gate. "
                "Also chain `omega deep-harvest \"<topic>\" --pages 500` + `omega expert \"<topic>\" --acquire --markdown`."
            ),
        })
    elif FAST_RESEARCH_RX.search(txt):
        routes.append({
            "intent": "DEEP_RESEARCH",
            "directive": (
                "[Omega->DEEP] NO FAST MODE: ALWAYS run deep 300-500 page Non-Consensus Max via "
                "`omega research \"<topic>\" --mode DEEP` (300p) or `--mode APEX` (500p) + "
                "`omega non-consensus \"<topic>\"` (HyperResearch 8-source scholar + pre-RRF syndication audit + vault-recall + Move-37). "
                "Domain-agnostic: auto-routes sports/health, finance/legal, gaming, tech/code, and general queries with zero tech token leakage."
            ),
        })

    if EXPERT_RX.search(txt):
        routes.append({
            "intent": "DOMAIN_EXPERT",
            "directive": "[Omega->EXPERT] Run `omega expert \"<topic>\" --acquire` (0 tokens, EN/ZH/JA/RU/KO + hostile traps -> saves reusable SkillForge playbook for <3ms future recall).",
        })

    if re.search(r"\b(?:polymarket|meme[ _-]?bot|quant|backtest|win.?rate|drawdown|whale.?heat|scout\.sqlite)\b", txt, re.IGNORECASE):
        routes.append({
            "intent": "QUANT",
            "directive": "[Omega->QUANT] Run `omega quant-scan --db all` (live Meme PnL/EV + Polymarket Gamma whale-heat) and `omega quant-backtest` (70/30 OOS optimizer) before advising.",
        })
    if re.search(r"\b(?:biomech|bar.?path|rep.?velocity|sticking.?point|form.?check|armwrestling.?video|lift.?video)\b", txt, re.IGNORECASE):
        routes.append({
            "intent": "BIOMECH",
            "directive": "[Omega->BIOMECH] Run `omega biomech <video>` for streaming FFmpeg rep velocity, sticking points, bar-path SVG, peak frames & 0.35x slow-mo.",
        })
    if re.search(r"\b(?:playwright|headless.?browser|click.?button|fill.?form|submit.?form|scrape.?spa|cdp)\b", txt, re.IGNORECASE):
        routes.append({
            "intent": "BROWSE",
            "directive": "[Omega->BROWSE] Use `omega browse <url> --session <s> --fill/--click/--submit/--extract/--js` (Chrome-131 TLS + sandboxed Happy-DOM V8 + WebSocket CDP).",
        })
    if re.search(r"\b(?:egm|goldfish|design.?spec|architecture.?review)\b", txt, re.IGNORECASE):
        routes.append({
            "intent": "EGM",
            "directive": "[Omega->EGM] Run `omega egm <spec>` for zero-context Goldfish pre-code architect teardown before writing code.",
        })

    if CRITIC_RX.search(txt):
        routes.append({
            "intent": "SKEPTICAL_CRITIC",
            "directive": "[Omega->CRITIC] Run `omega critic --llm --transcript <path>` FIRST ($0 fresh-context Gemini REST critic + MemoHarness auto-evolution); only spawn `omega-prosecutor` subagent for deep multi-file code audits.",
        })

    if CODEGRAPH_RX.search(txt):
        routes.append({
            "intent": "CODEGRAPH",
            "directive": "[Omega->AST] Run `omega code find|callers <sym>` (<5ms) before reading whole files.",
        })

    if FEED_RX.search(txt):
        routes.append({
            "intent": "AI_FEED",
            "directive": "[Omega->FEED] Run `omega feed` (0 tokens: smol.ai X/Twitter digest + HF Daily Papers + Lobsters + Simon Willison + Google AI + V2EX/Habr/GeekNews).",
        })

    if MISSION_RX.search(txt):
        routes.append({
            "intent": "MISSION",
            "directive": "[Omega->MISSION] Track goal persistently via `omega mission new` and `omega problem add`.",
        })

    if STATUS_RX.search(txt):
        routes.append({
            "intent": "STATUS",
            "directive": "[Omega->STATUS] Run `omega dashboard` and `omega suite` (live measured health) and summarize plainly.",
        })

    if OBSIDIAN_RX.search(txt):
        routes.append({
            "intent": "OBSIDIAN_SYNC",
            "directive": "[Omega->OBSIDIAN] Run `omega obsidian sync` (two-way Inbox ingest + Knowledge Graph rebuild).",
        })

    if DREAM_RX.search(txt):
        routes.append({
            "intent": "DREAM",
            "directive": "[Omega->DREAM] Run `omega dream run` (failure clustering, GraphRAG edges, AST CodeGraph, skill pruning).",
        })

    if MCP_MODE_RX.search(txt):
        routes.append({
            "intent": "MCP_MODE",
            "directive": "[Omega->MCP] Run `python3 ~/tools/mcp_toggle.py status` or `omega mcp-mode light|ultra|full`.",
        })

    if COMPACT_RX.search(txt):
        routes.append({
            "intent": "COMPACT_HANDOFF",
            "directive": "[Omega->COMPACT] Native `/compact` preserves lossless anchor automatically; use `omega handoff` for a <750-char fresh-chat card.",
        })

    if DEBUG_RX.search(txt):
        routes.append({
            "intent": "DEBUG",
            "directive": "[Omega->DEBUG] Reproduce with timestamp, read exact logs/code first, verify failure+healthy cases with tests before claiming fixed.",
        })

    if CODING_RX.search(txt):
        routes.append({
            "intent": "CODING",
            "directive": "[Omega->CODING] Route directly to `omega build` (Neon Plan -> Muse Ember/DeepSeek-1214 coder -> Unmocked Test Gate -> Failure Audit -> Rebuild) and `omega sandbox` for isolated runs; never claim DONE without the verify gate exiting 0.",
        })

    if APEX_STRATEGY_RX.search(txt):
        routes.append({
            "intent": "APEX_STRATEGY",
            "directive": '[Omega->APEX] Run omega apex "<goal>" (Move-37 -> Bayesian EIG -> 2,000 GEL Ruin-Floor -> VeriHarness) and omega sniper list.',
        })

    if OM_MEMORY_RX.search(txt):
        routes.append({
            "intent": "OM_MEMORY",
            "directive": '[Omega->OM] Run omega om query "<q>" (<5ms FTS5) and omega mind context.',
        })

    if PERSIST_RX.search(txt):
        routes.append({
            "intent": "PERSIST",
            "directive": "[Omega->PERSIST] Arm Persistent Mode (omega persist oc-start or /persist) with a concrete verify gate.",
        })

    if HANDOFF_RX.search(txt):
        routes.append({
            "intent": "HANDOFF",
            "directive": "[Omega->HANDOFF] Run `omega handoff` and return a crisp copy-ready fresh-chat handoff card.",
        })

    if CRAWL_RX.search(txt):
        routes.append({
            "intent": "BULK_CRAWL",
            "directive": "[Omega->CRAWL] Run `omega deep-harvest \"<topic>\" --pages 500` (0 tokens, Scrapling + curl_cffi -> local SQLite FTS5) and synthesize from top lane-diverse BM25 hits.",
        })

    if ANDROID_UID2000_RX.search(txt):
        routes.append({
            "intent": "ANDROID_UID2000",
            "directive": (
                "[Omega->ANDROID_UID2000] Hardware truth: POCO F6 Pro = Redmi K70 (红米K70 / vermeer, 骁龙8Gen2, 澎湃OS). "
                "Concise Systems Protocol (prefer AxManager `axsh` FIRST via `BRIDGE=$(command -v axsh || command -v rish)`; NO obvious English search_web spam, NO multi edit_file, NO DeepInvestigator subagent chains, NO rambling thinking loops): "
                "(1) Run `omega research` FIRST (auto-expands to native CN 红米K70 + 触控采样率/跟手性/温控 & RU terms across 32 indexes) + `omega recall`; cap `search_web` <=2 gap-fills (NEVER English-only `\"POCO F6 Pro\"` or `site:source.android.com`). "
                "(2) Batch ALL live read-only probes (`dumpsys input`, `dumpsys SurfaceFlinger`, `cmd device_config list input_native_boot`, `cmd game`, `getprop`) + rollback snapshot into ONE command, and ALL verified reversible writes into ONE script. "
                "(3) Reject placebo props — every tweak requires verified BEFORE/AFTER metrics (`dumpsys gfxinfo`, `SurfaceFlinger renderRate`, `dumpsys input`). "
                "(4) Batch 2+ edits in ONE `omega codemode run -` and verify with `$0` `omega critic --llm`; keep reply crisp."
            ),
        })

    # When a long context dump (>900 chars) precedes the user's real trailing instruction,
    # sort routes matched in the trailing 500 chars ahead of incidental header/paste matches.
    if len(txt) > 900 and len(routes) > 2:
        tail = txt[-500:]
        tail_intents = {r["intent"] for r in classify_user_intent(tail)}
        if tail_intents:
            routes.sort(key=lambda r: (0 if r["intent"] in tail_intents else 1))

    return routes


_NEGATED_SPAN_RX = re.compile(
    r"\b(?:not|no|never|without|skip|ignore|excluding|except|instead\s+of|rather\s+than)\b"
    r"(?:\s+\w+){0,4}?\s+(\w{3,})",
    re.IGNORECASE,
)


def _negated_terms(user_input: str) -> set[str]:
    """Extract explicitly negated nouns ('not just random stuff like apify' -> {'apify', ...})."""
    neg: set[str] = set()
    low = (user_input or "").lower()
    low = re.sub(
        r"\bwithout\s+(?:hitting|breaking|failing|crashing|losing|wasting|risking|dropping|regressing)\b[^.!?;\n]{0,60}",
        " ",
        low,
    )
    for m in re.finditer(
        r"\b(?:not|no|never|without|skip|ignore|excluding|instead\s+of|rather\s+than)\b([^.!?;\n]{1,60})",
        low,
    ):
        for w in re.findall(r"[a-z0-9_]{3,}", m.group(1)):
            neg.add(w)
    return neg


def strip_negated_clauses(user_input: str) -> str:
    """Remove negated tail clauses ('and not just random stuff like apify') before memory/ACE matching.

    Only the negated verb phrase is stripped (e.g. "not use python"), never the rest of the
    sentence, so a following positive clause such as "build this in rust" is preserved.
    """
    return re.sub(
        r"\b(?:and\s+)?not\s+(?:just\s+)?[a-z0-9_]+(?:\s+[a-z0-9_]+){0,4}",
        " ",
        user_input or "",
        flags=re.IGNORECASE,
    )


def infer_task_family(user_input: str) -> str | None:
    """Infer Scoped-ORC task_family from natural language so JIT hydration avoids cross-domain bleed."""
    # Rank by number of distinct matched synonym families; tie -> last (most specific OS rules).
    scores: dict[str, int] = {}
    for rx, _, fam in JIT_SYNONYMS:
        if rx.search(user_input):
            scores[fam] = scores.get(fam, 0) + 1
    if not scores:
        return None
    return max(scores, key=lambda f: (scores[f], list(scores).index(f)))


def _tokenize_words(text: str) -> set[str]:
    words: set[str] = set()
    for tok in re.findall(r"[a-z0-9][a-z0-9_-]*", text.lower()):
        if len(tok) >= 2:
            words.add(tok)
        for part in re.split(r"[-_]+", tok):
            if len(part) >= 3:
                words.add(part)
    return words


def _match_installed_skills(
    user_input: str,
    *,
    limit: int = 3,
    exclude_skills: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Word-boundary + frontmatter-weighted skill matcher over installed skill roots."""
    roots = (
        os.path.expanduser("~/.gemini/config/skills"),
        os.path.expanduser("~/.config/opencode/skills"),
    )
    tokens = _tokenize_words(user_input or "") - JIT_STOP
    if not tokens:
        return []
    ex = exclude_skills or set()
    keyword_bridge: dict[str, set[str]] = {
        "attentionheads-full": {
            "attention", "heads", "move", "37", "ambitious", "delusional",
            "superintelligent", "strategy", "apex", "contrarian", "wire", "os",
        },
        "goal-os": {
            "goal", "persist", "persistent", "autonomous", "plan", "build",
            "mission", "verify", "fix", "finish", "complete",
        },
        "omega-unified-os": {
            "omega", "os", "coding", "code", "build", "android", "harness",
            "wire", "autonomous", "systems", "system", "debug", "optimize",
        },
    }
    scored: list[tuple[int, str, dict[str, Any]]] = []
    seen_names: set[str] = set()
    for skills_root in roots:
        if not os.path.isdir(skills_root):
            continue
        try:
            entries = sorted(os.listdir(skills_root))
        except OSError:
            continue
        for name in entries:
            if name in seen_names or name in ex:
                continue
            skill_dir = os.path.join(skills_root, name)
            md_path = os.path.join(skill_dir, "SKILL.md")
            if not os.path.isdir(skill_dir) or not os.path.isfile(md_path):
                continue
            seen_names.add(name)
            head = ""
            try:
                with open(md_path, encoding="utf-8", errors="ignore") as fh:
                    head = fh.read(3000)
            except OSError as _exc:
                _omega_swallow(f"router_match_skill_{name}", _exc, hot=True)
                head = ""
            description = ""
            for line in head.splitlines():
                stripped = line.strip()
                if stripped.lower().startswith("description:"):
                    description = stripped.split(":", 1)[1].strip().strip('"').strip("'")
                    break
            name_words = _tokenize_words(name.replace("-", " "))
            desc_words = _tokenize_words(description)
            body_words = _tokenize_words(head)
            score = 3 * sum(1 for t in tokens if t in name_words)
            score += 2 * sum(1 for t in tokens if t in keyword_bridge.get(name, set()))
            score += 2 * sum(1 for t in tokens if len(t) >= 3 and t in desc_words)
            score += sum(1 for t in tokens if len(t) >= 3 and t in body_words and t not in desc_words)
            if score <= 0:
                continue
            procedure = (description or " ".join(head.split())[:240] or name)[:240]
            scored.append((score, name, {
                "skill_id": name,
                "utility_score": min(0.99, 0.55 + 0.08 * score),
                "procedure": procedure,
            }))
    scored.sort(key=lambda item: (-item[0], item[1]))
    cap = max(0, int(limit))
    return [card for _, _, card in scored[:cap]]


def swan_prefetch_hint_block(
    current_tool: str,
    current_path: str,
    *,
    cache_path: Any = None,
    start_line: int | None = None,
    end_line: int | None = None,
) -> str:
    """SWAN (arXiv:2612.00940) hint block; "" when no cache/recommendation (0 bloat)."""
    tool = str(current_tool or "").strip()
    path = str(current_path or "").strip()
    if not tool or not path:
        return ""
    try:
        from pathlib import Path as _Path

        from omega_core.tool_chain_router import WideReadPool, _DEFAULT_CACHE

        _cache = _Path(cache_path) if cache_path else _DEFAULT_CACHE
        if not _cache.is_file():
            return ""
        _hint = WideReadPool().prefetch_hint(
            tool, path, start_line=start_line, end_line=end_line, cache_path=_cache
        )
    except Exception as _exc:
        _omega_swallow("router_swan_prefetch", _exc, hot=True)
        return ""
    _recs = _hint.get("recommended_tools") or []
    if not _recs:
        return ""
    _win = _hint.get("wide_window") or {}
    return (
        f"<swan_prefetch tool={tool!r} path={path!r} "
        f"next={','.join(str(r) for r in _recs)} "
        f"wide={_win.get('start_line')}-{_win.get('end_line')} />"
    )


# SWAN prefetch alias (router-level entry point).
prefetch_hint_block = swan_prefetch_hint_block


def jit_hydrate_memories(
    user_input: str,
    paths: OmegaPaths,
    *,
    max_chars: int = 650,
    exclude_keys: set[str] | None = None,
    exclude_skills: set[str] | None = None,
) -> tuple[str, list[str], list[str]]:
    """Zero-tool-call Multilingual Scoped-ORC JIT Context + SkillForge Hydration (returns text, new_keys, new_skills)."""
    if len(user_input.strip()) < 2:
        return "", [], []
    ex_keys = exclude_keys or set()
    ex_skills = exclude_skills or set()
    neg_words = _negated_terms(user_input) - JIT_STOP
    clean_input = strip_negated_clauses(user_input)

    terms = [
        w
        for w in tokenize_multilingual(clean_input, min_latin=3, min_cjk=2, max_tokens=10)
        if w.lower() not in JIT_STOP and w.lower() not in neg_words
    ]
    inferred_fam = infer_task_family(clean_input)
    syns: list[str] = []
    for rx, syn, _ in JIT_SYNONYMS:
        if rx.search(clean_input) and syn.lower() not in neg_words and syn not in terms and syn not in syns:
            syns.append(syn)
    # Keep real user terms in the top-5 query; synonyms only fill remaining slots.
    terms = list(dict.fromkeys(terms + syns))
    if not terms:
        return "", [], []

    query = safe_fts_query(" ".join(terms[:5]), mode="OR", max_terms=5)
    try:
        kf = KnowledgeFabric(paths)
        hits = kf.graph_search(
            query,
            task_family=inferred_fam,
            caller_ring=R2_WORKSPACE,
            hops=1,
            limit=max(6, 4 + len(ex_keys)),
        )
    except Exception as _exc:
        _omega_swallow("router_jit_kf_search", _exc, hot=True)
        hits = []

    # Cross-surface Organ 1 <-> Organ 2 compounding: pull federated memory_door hits
    if _live_background_ok(paths) or os.environ.get("OMEGA_STORES"):
        md_mod = _load_exocortex_sibling("memory_door")
        if md_mod is not None and hasattr(md_mod, "search"):
            try:
                seen_texts = {str(h.get("text") or "")[:80] for h in hits}
                anchor_term = max(terms[:5], key=len)
                door_hits: list[dict[str, Any]] = []
                for row in (md_mod.search(anchor_term, limit=3, unified=False) or []):
                    if not isinstance(row, dict) or row.get("error"):
                        continue
                    r_text = str(row.get("snippet") or row.get("text") or "").strip()
                    if not r_text or r_text[:80] in seen_texts:
                        continue
                    r_store = str(row.get("store") or "door")
                    r_src = str(row.get("source") or "memory_door")
                    r_key = f"door/{r_store}:{r_src[:28]}"
                    entry = {"key": r_key, "text": r_text, "match_hop": 0}
                    if r_store == "notes" or "[self_evolve" in r_text:
                        door_hits.insert(0, entry)
                    else:
                        door_hits.append(entry)
                    seen_texts.add(r_text[:80])
                    if len(door_hits) >= 2:
                        break
                if door_hits:
                    hits = door_hits[:1] + hits + door_hits[1:]
            except Exception as _exc:
                _omega_swallow("router_jit_memory_door", _exc, hot=True)

    try:
        skills = _match_installed_skills(
            clean_input,
            limit=max(6, 3 + len(ex_skills)),
            exclude_skills=ex_skills,
        )
    except Exception as _exc:
        _omega_swallow("router_jit_skills", _exc, hot=True)
        skills = []

    def _hits_negated(txt: str) -> bool:
        if not neg_words:
            return False
        low_t = txt.lower()
        return any(len(nw) >= 4 and re.search(rf"\b{re.escape(nw)}\b", low_t) for nw in neg_words)

    hits = [h for h in hits if h["key"] not in ex_keys and not _hits_negated(f"{h['key']} {h.get('text', '')}")][:3]
    # MUG (arXiv:2612.09200): drop redundant/echo JIT hits before injection;
    # at poison_rate_est >= 0.49 untrusted movement-only snippets are dropped.
    if hits:
        try:
            from omega_core.belief_calibrator import marginal_utility_gate

            _poison_est = 0.0
            _raw_poison = os.environ.get("OMEGA_POISON_RATE_EST", "")
            if _raw_poison:
                try:
                    _poison_est = float(_raw_poison)
                except ValueError:
                    _poison_est = 0.0
            _mug = marginal_utility_gate(clean_input, hits, poison_rate_est=_poison_est, max_keep=3)
            _kept_idx = set(_mug.get("kept_indices") or [])
            hits = [h for _i, h in enumerate(hits) if _i in _kept_idx]
        except Exception as _exc:
            _omega_swallow("router_jit_mug", _exc, hot=True)
    skills = [s for s in skills if s["skill_id"] not in ex_skills][:2]
    # Automatic Scar-Tissue Trap Radar (MemoHarness episodic_bank -> prevents repeating solved bugs!)
    scars: list[dict] = []
    if os.path.isfile(paths.evolution_db):
        try:
            import sqlite3
            from .db import open_sqlite
            with open_sqlite(paths.evolution_db, read_only=True, timeout=10.0, row_factory=sqlite3.Row) as ec:
                has_ep = ec.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='episodic_fts'").fetchone()
                if has_ep:
                    srows = ec.execute(
                        "SELECT b.ep_id, b.domain, b.outcome, b.lesson FROM episodic_bank b JOIN episodic_fts f ON b.ep_id = f.ep_id "
                        "WHERE b.lesson != '' AND episodic_fts MATCH ? ORDER BY bm25(episodic_fts) LIMIT 2",
                        (query,),
                    ).fetchall()
                    scars = [
                        dict(r)
                        for r in srows
                        if f"scar/{r['ep_id']}" not in ex_keys and not _hits_negated(str(r["lesson"] or ""))
                    ]
        except Exception as _exc:
            _omega_swallow("router_jit_scars", _exc, hot=True)
            scars = []

    if not hits and not skills and not scars:
        return "", [], []

    blocks: list[str] = []
    added_keys: list[str] = []
    added_skills: list[str] = []

    if hits:
        lines = ["<jit_hydrated_context>"]
        used = len(lines[0]) + len("</jit_hydrated_context>") + 2
        for h in hits:
            entry = f"- [{h['key']}|h{h.get('match_hop', 0)}] {h['text'].replace(chr(10), ' ')[:240]}"
            if used + len(entry) + 1 > max_chars:
                break
            lines.append(entry)
            used += len(entry) + 1
            added_keys.append(h["key"])
        lines.append("</jit_hydrated_context>")
        if added_keys:
            blocks.append("\n".join(lines))

    if skills:
        slines = ["<jit_forged_skills>"]
        sused = len(slines[0]) + len("</jit_forged_skills>") + 2
        for s in skills:
            entry = f"- [{s['skill_id']}|u={s['utility_score']:.2f}] {s['procedure'].replace(chr(10), ' ')[:140]}"
            if sused + len(entry) + 1 > 480:
                break
            slines.append(entry)
            sused += len(entry) + 1
            added_skills.append(s["skill_id"])
        slines.append("</jit_forged_skills>")
        if added_skills:
            blocks.append("\n".join(slines))

    if scars:
        tlines = ["<jit_scar_tissue>"]
        for sc in scars:
            _out = str(sc.get("outcome") or "").lower()
            _tag = "DIRECTIVE" if _out in ("win", "pass", "approve") else "TRAP"
            tlines.append(f"- [{_tag}:{sc['domain']}] {sc['lesson'][:180]}")
            added_keys.append(f"scar/{sc['ep_id']}")
        tlines.append("</jit_scar_tissue>")
        blocks.append("\n".join(tlines))

    return "\n".join(blocks), added_keys, added_skills


_TRIVIAL_GREETING_RX = re.compile(
    r"^(?:hi+|hello+|hey+|yo+|ok(?:ay)?|k|thx|thanks|thank\s+you|yes|no|yep|nope|"
    r"cool|nice|got\s+it|sounds\s+good|continue|go\s+ahead|gm|gn|ping|test)[!.?\s]*$",
    re.IGNORECASE,
)


def _allocate_thinking(user_input: str) -> dict[str, str]:
    """Deterministic <0.1ms complexity tierer (replaces archived thinking_allocator=None)."""
    txt = (user_input or "").strip()
    if not txt:
        return {"tier": "trivial"}
    if len(txt) < 16 and _TRIVIAL_GREETING_RX.match(txt):
        return {"tier": "trivial"}
    has_substantive_rx = any(
        rx.search(txt)
        for rx in (
            CODING_RX,
            APEX_STRATEGY_RX,
            DEEP_RESEARCH_RX,
            FAST_RESEARCH_RX,
            ANDROID_UID2000_RX,
            CRITIC_RX,
            PERSIST_RX,
            DEBUG_RX,
            EXPERT_RX,
            CODEGRAPH_RX,
            OM_MEMORY_RX,
        )
    )
    if len(txt) <= 10 and not has_substantive_rx and "/" not in txt:
        return {"tier": "trivial"}
    low = txt.lower()
    if "/goal" in low or "/boost" in low or "voice note" in low:
        return {"tier": "max"}
    axes = sum(
        bool(rx.search(txt))
        for rx in (CODING_RX, APEX_STRATEGY_RX, DEEP_RESEARCH_RX, ANDROID_UID2000_RX, CRITIC_RX, DEBUG_RX)
    )
    if axes >= 3 or (axes >= 2 and len(txt) >= 180):
        return {"tier": "max"}
    if axes >= 2 or DEEP_RESEARCH_RX.search(txt) or CRITIC_RX.search(txt) or ANDROID_UID2000_RX.search(txt):
        return {"tier": "deep"}
    if len(txt) >= 200 and has_substantive_rx:
        return {"tier": "deep"}
    return {"tier": "standard"}


def _trim_xml_item_block(block: str, budget: int) -> tuple[str, list[str]]:
    """Trim an XML item block (<tag>\n- [...]\n</tag>) at line boundaries without breaking XML."""
    lines = block.splitlines()
    if len(lines) < 3 or not lines[0].startswith("<") or not lines[-1].startswith("</"):
        return "", []
    header = lines[0]
    footer = lines[-1]
    wrapper_len = len(header) + len(footer) + 2
    if budget < wrapper_len:
        return "", []
    kept = [header]
    kept_entries: list[str] = []
    used = wrapper_len
    for ln in lines[1:-1]:
        if used + len(ln) + 1 > budget:
            break
        kept.append(ln)
        kept_entries.append(ln)
        used += len(ln) + 1
    if not kept_entries:
        return "", []
    kept.append(footer)
    return "\n".join(kept), kept_entries


def _split_jit_blocks(jit_txt: str) -> list[tuple[str, str]]:
    """Split jit_hydrate_memories output into (tag_name, whole_xml_block) pairs."""
    out: list[tuple[str, str]] = []
    for tag in ("jit_hydrated_context", "jit_forged_skills", "jit_scar_tissue"):
        start_tok = f"<{tag}>"
        end_tok = f"</{tag}>"
        s_idx = jit_txt.find(start_tok)
        if s_idx < 0:
            continue
        e_idx = jit_txt.find(end_tok, s_idx)
        if e_idx < 0:
            continue
        out.append((tag, jit_txt[s_idx : e_idx + len(end_tok)]))
    return out


def route_invocation(payload: dict[str, Any], paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Stateful KV-cache-safe hook router + Lossless Post-Compact Anchor + Scoped JIT Hydrator."""
    p = paths or get_paths()
    user_input = strip_expansion_blocks(str(payload.get("lastUserInput") or ""))
    raw_cid = str(payload.get("conversationId") or "default")
    conv_id = re.sub(r"[^a-zA-Z0-9_-]", "", raw_cid)[:48] or "default"
    if conv_id != raw_cid:
        conv_id = f"{conv_id}-{hashlib.sha256(raw_cid.encode('utf-8')).hexdigest()[:8]}"
    ensure_dirs(p)

    # Resolve cached spoken voice transcript (<1ms) even when slash commands are glued ("/goal/boostVoice Note (1:06)")
    if conv_id != "default" and re.search(r"voice\s*note(?:\s*\([^)]+\))?", user_input, re.IGNORECASE) and len(user_input.strip()) < 90:
        try:
            _up = os.path.expanduser(f"~/.gemini/antigravity-cli/brain/{conv_id}/.user_uploaded")
            if os.path.isdir(_up):
                _mp4s = sorted(
                    (os.path.join(_up, f) for f in os.listdir(_up) if f.startswith("media_") and f.endswith(".mp4")),
                    key=os.path.getmtime,
                    reverse=True,
                )
                if _mp4s:
                    from .voice_transcribe import lookup_cached_transcript
                    _vc = lookup_cached_transcript(_mp4s[0], paths=p)
                    if _vc and _vc.get("text"):
                        user_input = str(_vc["text"])
        except Exception as _exc:
            _omega_swallow("router_voice_resolve", _exc, hot=True)

    msg_hash = hashlib.sha256(user_input.encode("utf-8")).hexdigest()[:16] if user_input else ""
    st_path = os.path.join(p.state_dir, f"{conv_id}_router.json")
    tpath_hint = str(payload.get("transcriptPath") or "").strip()

    def _run_locked() -> dict[str, Any]:
        # P0 FIX: Check post-compact anchor inside lock BEFORE user_input dedup!
        anchor_msg = maybe_post_compact_message(conv_id, p)
        compacted_now = bool(anchor_msg)
        if not user_input and not compacted_now:
            return {}

        st: dict[str, Any] = {
            "last_msg_hash": "",
            "injected_keys": [],
            "injected_skills": [],
            "injected_intents": [],
            "injected_crystals": [],
            "recent_user_turns": [],
        }
        if os.path.exists(st_path):
            try:
                with open(st_path, encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    st.update(loaded)
            except Exception as _exc:
                _omega_swallow("router", _exc, hot=True)

        # On a fresh compaction checkpoint, reset ALL session-injected sets & hashes so post-compact turns NEVER suffer amnesia!
        if compacted_now:
            st["injected_keys"] = []
            st["injected_skills"] = []
            st["injected_intents"] = []
            st["injected_crystals"] = []
            st["injected_ace_bullets"] = []
            st["injected_hashes"] = []
            st["tools_injected"] = False
            st["profile_injected"] = False
            st["om_injected"] = False
            st["pinned_injected"] = False
            st["self_model_injected"] = False
            st["thinking_allocated"] = False
            st["depth_injected"] = False
            st["dsh_prospective_injected"] = False
            st["kv_checked"] = False
            st["kv_warned_models"] = []

        is_new_user_msg = bool(user_input) and (st.get("last_msg_hash") != msg_hash)
        _alloc = thinking_allocator.allocate_thinking(user_input) if thinking_allocator else _allocate_thinking(user_input)
        tier = str(_alloc.get("tier") or "standard")
        is_trivial = (tier == "trivial") and (not compacted_now)

        # Two-Lane KV-Prefix Architecture:
        # Lane A = 100% cache-static session anchors (byte 0 preserved across turns)
        # Lane B = volatile / per-turn steering appended AFTER Lane A
        # Entry tuple: (text, is_anchor, kind, commit_meta)
        lane_a: list[tuple[str, bool, str, Any]] = []
        lane_b: list[tuple[str, bool, str, Any]] = []

        if anchor_msg:
            lane_a.append((anchor_msg, True, "anchor", None))

        # Lane A: Static <omega_tools> on Turn 1 / post-compact (skip on trivial greetings)
        tools_just_injected = False
        if not is_trivial and not st.get("tools_injected") and (bool(user_input) or compacted_now):
            try:
                _tm = get_live_tool_manifest(p)
                if _tm:
                    def _commit_tools(_kept: str) -> None:
                        st["tools_injected"] = True
                    lane_a.append((_tm, True, "tools", _commit_tools))
                    tools_just_injected = True
            except Exception as _exc:
                _omega_swallow("router_tools", _exc, hot=True)

        # SWAN prefetch (arXiv:2612.00940): only when the hook payload names a
        # current tool+path AND the tool-chain cache yields >=1 recommendation.
        if is_new_user_msg:
            _swan_tool = str(payload.get("currentTool") or payload.get("toolName") or payload.get("tool") or "")
            _swan_path = str(payload.get("currentPath") or payload.get("path") or payload.get("filePath") or "")
            if _swan_tool and _swan_path:
                _swan_block = swan_prefetch_hint_block(_swan_tool, _swan_path)
                if _swan_block:
                    lane_b.append((_swan_block, False, "swan_prefetch", None))

        # Lane B: Pushback anticipation (tight domain-scoped; deduped by content hash
        # in st so the KV prefix stays untouched on repeat turns).
        if not is_trivial and user_input:
            try:
                from .pushback_anticipator import build_pre_turn_anticipation

                _ant_block = build_pre_turn_anticipation(user_input, paths=p)
                if _ant_block:
                    _ant_hash = hashlib.sha1(_ant_block.encode("utf-8", errors="ignore")).hexdigest()[:12]
                    if _ant_hash not in (st.get("anticipate_hashes") or []):

                        def _commit_anticipate(_kept: str, _h: str = _ant_hash) -> None:
                            _lst = list(st.get("anticipate_hashes") or [])
                            if _h not in _lst:
                                _lst.append(_h)
                            st["anticipate_hashes"] = _lst[-16:]

                        lane_b.append((_ant_block, False, "xml_atomic", _commit_anticipate))
            except Exception as _exc:
                _omega_swallow("router_anticipate", _exc, hot=True)

        # Lane B: Universal 7-Level Maximizer (only fires compact directive on first-seen
        # domain/mode when XY trap, frustration, or hard-boundary block is detected; 0 bytes on repeat turns).
        if is_new_user_msg and not is_trivial and user_input and len(user_input.strip()) >= 12:
            try:
                from .maximizer import maximize_request

                _mx = maximize_request(user_input, persist_mission=False, paths=p)
                _mx_int = _mx.get("intent") or {}
                _mx_prem = _mx.get("premise") or {}
                _mx_auth = str(_mx.get("authorization_status") or "AUTHORIZED_LOCAL")
                _mx_dom = str(_mx_int.get("domain") or "general")
                _mx_mode = str(_mx_int.get("request_mode") or "")
                _mx_trigger = bool(
                    _mx_auth != "AUTHORIZED_LOCAL"
                    or _mx_prem.get("xy_trap_detected")
                    or _mx_int.get("frustration_signal")
                )
                if _mx_trigger:
                    _mx_sig = f"{_mx_dom}:{_mx_mode}:{_mx_auth}"
                    if _mx_sig not in (st.get("maximize_sigs") or []):
                        _push = str(_mx_prem.get("pushback_line_1") or _mx.get("upgraded_objective") or "").strip()[:175]
                        _mx_block = (
                            f'<omega_maximize domain="{_mx_dom}" auth="{_mx_auth}">'
                            f"{_push}</omega_maximize>"
                        )

                        def _commit_maximize(_kept: str, _s: str = _mx_sig) -> None:
                            _lst = list(st.get("maximize_sigs") or [])
                            if _s not in _lst:
                                _lst.append(_s)
                            st["maximize_sigs"] = _lst[-12:]

                        lane_b.append((_mx_block, False, "xml_atomic", _commit_maximize))
            except Exception as _exc:
                _omega_swallow("router_maximizer", _exc, hot=True)

        # Lane B: Vibe shield (only detect frustration on new user messages; pass recent_user_turns)
        try:
            _vibe_mod = _load_exocortex_sibling("vibe_shield")
            if _vibe_mod is not None and is_new_user_msg:
                _recent_turns = list(st.get("recent_user_turns") or [])
                _fr = _vibe_mod.detect_frustration(user_input, recent_user_turns=_recent_turns)
                if isinstance(_fr, dict) and _fr.get("halt_blind_edits"):
                    _sigs = ", ".join(str(s) for s in (_fr.get("signals") or []))
                    lane_b.append((
                        f"<vibe_frustration_halt>Frustration score {_fr.get('score')} "
                        f"({_fr.get('level')}): halt blind edits — restate the spec and "
                        f"confirm before editing. Signals: {_sigs}</vibe_frustration_halt>",
                        True,
                        "vibe_halt",
                        None,
                    ))
            if _vibe_mod is not None and _om_guard_ok():
                _quota = _vibe_mod.check_quota_floor()
                _banner = str(_quota.get("router_banner") or "") if isinstance(_quota, dict) else ""
                if _banner:
                    lane_b.append((_banner, True, "quota", None))
        except Exception as _exc:
            _omega_swallow("router_vibe_shield", _exc, hot=True)

        # Lane B: Friction alert + KV drift / model-switch warnings
        if is_new_user_msg:
            try:
                from .self_heal import build_friction_alert as _early_friction

                _alert_txt, _new_fts = _early_friction(
                    conv_id,
                    last_seen_ts=int(st.get("last_friction_ts") or 0),
                    paths=p,
                )
                if _alert_txt:
                    def _commit_friction(_kept: str, _fts: int = _new_fts) -> None:
                        st["last_friction_ts"] = _fts
                    lane_b.append((_alert_txt, True, "self_heal", _commit_friction))
            except Exception as _exc:
                _omega_swallow("router_self_heal_early", _exc, hot=True)

            _cfg_warn = _config_drift_warning(st)
            if _cfg_warn:
                lane_b.append((_cfg_warn, True, "kv_cfg", None))
            if re.search(r"\b(?:research|edge|discovery|non-consensus|play)\b", user_input, re.IGNORECASE):
                try:
                    from .organism import routing_directive

                    _organism_directive = routing_directive(user_input, p)
                    if _organism_directive:
                        lane_b.append((_organism_directive, False, "organism_routing", None))
                except Exception as _exc:
                    _omega_swallow("router_organism_routing", _exc, hot=True)

        _kv_warn = _kv_switch_warning(conv_id, st, transcript_path=tpath_hint)
        if _kv_warn:
            lane_b.append((_kv_warn, True, "kv_switch", None))

        # Lane B (non-anchor): Live Scroll-Vision Mind Mirror & Observational Memory
        if not is_trivial and not st.get("profile_injected") and (bool(user_input) or compacted_now) and _live_background_ok(p):
            try:
                _mm_candidates: list[str] = []
                if os.environ.get("OMEGA_SHARED_ROOT"):
                    _mm_candidates.append(os.path.join(os.environ["OMEGA_SHARED_ROOT"], "mind", "MIND_MODEL.md"))
                elif not os.environ.get("OMEGA_HOME"):
                    _mm_candidates.append("/sdcard/Documents/OmegaVault/omega_shared/mind/MIND_MODEL.md")
                _mm_candidates.append(os.path.join(p.omega_home, "mind", "MIND_MODEL.md"))
                _mm_txt = ""
                for _mfp in _mm_candidates:
                    if os.path.isfile(_mfp):
                        with open(_mfp, encoding="utf-8", errors="replace") as _mf:
                            _mm_txt = _mf.read(800).strip()
                        break
                if _mm_txt:
                    def _commit_mirror(_kept: str) -> None:
                        st["profile_injected"] = True
                    lane_b.append((f"<live_mind_mirror>\n{_mm_txt}\n</live_mind_mirror>", False, "xml_atomic", _commit_mirror))
                else:
                    st["profile_injected"] = True
            except Exception as _exc:
                _omega_swallow("router_mind_mirror", _exc, hot=True)

        if not is_trivial and not st.get("om_injected") and (bool(user_input) or compacted_now) and _live_background_ok(p):
            try:
                _om_mod = _load_exocortex_sibling("observational_memory")
                if _om_mod is not None:
                    _om_block = _om_mod.render_cache_stable_block(max_chars=550)
                    if _om_block:
                        def _commit_om(_kept: str) -> None:
                            st["om_injected"] = True
                        lane_b.append((_om_block, False, "xml_atomic", _commit_om))
            except Exception as _exc:
                _omega_swallow("router_om_block", _exc, hot=True)

        if not is_new_user_msg:
            try:
                from .cognitive_kernel import render_bypass_ladder
                _bl = render_bypass_ladder(conv_id, paths=p)
                if _bl:
                    lane_b.append((_bl, False, "text", None))
            except Exception as _exc:
                _omega_swallow("router_bypass_ladder", _exc, hot=True)
            if compacted_now:
                if not st.get("profile_injected"):
                    st["profile_injected"] = True
                try:
                    from .cognitive_kernel import render_open_commitments
                    _oc_mid = render_open_commitments(conv_id, paths=p)
                    if _oc_mid:
                        lane_b.append((_oc_mid, False, "text", None))
                except Exception as _exc:
                    _omega_swallow("router_compact_commitments", _exc, hot=True)

        # Deliver pending background semantic intent-drift steer even mid-turn (one-shot, 0ms cost)
        try:
            from .session_monitor import consume_drift_alert as _consume_drift

            _drift_msg = _consume_drift(conv_id, paths=p)
            if _drift_msg:
                lane_b.append((_drift_msg, True, "drift", None))
        except Exception as _exc:
            _omega_swallow("router_drift_alert", _exc, hot=True)

        if is_new_user_msg:
            st["last_msg_hash"] = msg_hash
            _hist_turns = list(st.get("recent_user_turns") or [])
            _hist_turns.append(user_input[:500])
            st["recent_user_turns"] = _hist_turns[-4:]

            try:
                from .compact_anchor import record_user_principles as _rec_principles

                _rec_principles(conv_id, user_input, paths=p)
            except Exception as _exc:
                _omega_swallow("router_principles", _exc, hot=True)
            try:
                from .session_monitor import update_turn_goal as _mon_goal

                _mon_goal(conv_id, user_input, turn_hash=msg_hash, paths=p)
            except Exception as _exc:
                _omega_swallow("router_monitor_goal", _exc, hot=True)
            try:
                from .cognitive_kernel import (
                    render_open_commitments,
                    reset_turn_cognition,
                )
                reset_turn_cognition(conv_id, msg_hash, paths=p)
                _oc = render_open_commitments(conv_id, paths=p)
                if _oc and not is_trivial:
                    lane_b.append((_oc, False, "text", None))
            except Exception as _exc:
                _omega_swallow("router_cog_reset", _exc, hot=True)
            try:
                from .scope_ledger import latch_turn_scope, render_scope_ledger
                latch_turn_scope(conv_id, msg_hash, user_input, paths=p)
                _sl = render_scope_ledger(conv_id, paths=p)
                if _sl and not is_trivial:
                    lane_b.append((_sl, False, "text", None))
            except Exception as _exc:
                _omega_swallow("router_scope_ledger", _exc, hot=True)

            _verbose = os.environ.get("OMEGA_VERBOSE_ROUTER", "1") != "0"
            if (_verbose and not is_trivial and len(user_input.strip()) >= 40) or os.environ.get("OMEGA_FORCE_PRISM") == "1":
                try:
                    from .critic import build_cognitive_prism
                    from .decisions import route_harness_branch
                    _br = route_harness_branch(user_input, use_api=False, paths=p)
                    _prism = build_cognitive_prism(user_input, branch=str(_br.get("branch") or ""))
                    if _prism:
                        lane_b.append((_prism, True, "cognitive_prism", None))
                except Exception as _exc:
                    _omega_swallow("router_cognitive_prism", _exc, hot=True)
            if _verbose and not is_trivial:
                seen_intents = set(st.get("injected_intents") or [])
                routes = [r for r in classify_user_intent(user_input) if r["intent"] not in seen_intents][:2]
                for _rt in routes:
                    def _commit_intent(_kept: str, _intent: str = _rt["intent"]) -> None:
                        cur = list(st.get("injected_intents") or [])
                        if _intent not in cur:
                            cur.append(_intent)
                        st["injected_intents"] = cur[-20:]
                    lane_b.append((_rt["directive"], False, "text", _commit_intent))

                _positive_input = strip_negated_clauses(user_input)
                jit_txt, new_keys, new_skills = jit_hydrate_memories(
                    _positive_input or user_input,
                    p,
                    exclude_keys=set(st.get("injected_keys") or []),
                    exclude_skills=set(st.get("injected_skills") or []),
                )
                if jit_txt:
                    for _tag, _blk in _split_jit_blocks(jit_txt):
                        if _tag == "jit_hydrated_context":
                            def _commit_keys(kept_text: str) -> None:
                                kept_k = re.findall(r"^- \[([^|\]]+)\|", kept_text, re.MULTILINE)
                                if kept_k:
                                    st["injected_keys"] = list(dict.fromkeys(list(st.get("injected_keys") or []) + kept_k))[-40:]
                            lane_b.append((_blk, False, "xml_items", _commit_keys))
                        elif _tag == "jit_forged_skills":
                            def _commit_skills(kept_text: str) -> None:
                                kept_s = re.findall(r"^- \[([^|\]]+)\|", kept_text, re.MULTILINE)
                                if kept_s:
                                    st["injected_skills"] = list(dict.fromkeys(list(st.get("injected_skills") or []) + kept_s))[-20:]
                            lane_b.append((_blk, False, "xml_items", _commit_skills))
                        elif _tag == "jit_scar_tissue":
                            _scar_keys = [k for k in new_keys if k.startswith("scar/")]
                            def _commit_scars(_kept: str, _sk: list[str] = _scar_keys) -> None:
                                if _sk:
                                    st["injected_keys"] = list(dict.fromkeys(list(st.get("injected_keys") or []) + _sk))[-40:]
                            lane_b.append((_blk, False, "xml_atomic", _commit_scars))

            if not is_trivial:
                try:
                    from .skill_crystal import match_crystals, render_crystal_injection

                    _seen_crystals = set(st.get("injected_crystals") or [])
                    _cm = match_crystals(user_input, limit=2, paths=p, exclude_keys=_seen_crystals)
                    if _cm:
                        _ct = render_crystal_injection(user_input, limit=2, paths=p, exclude_keys=_seen_crystals)
                        if _ct:
                            _ckeys = [str(c["key"]) for c in _cm]
                            def _commit_crystals(_kept: str, _ck: list[str] = _ckeys) -> None:
                                st["injected_crystals"] = list(dict.fromkeys(list(st.get("injected_crystals") or []) + _ck))[-20:]
                            lane_b.append((_ct, False, "xml_atomic", _commit_crystals))
                except Exception as _exc:
                    _omega_swallow("router_crystals", _exc, hot=True)

                try:
                    from .ace_sidecar import proactive_check as _ace_check

                    _seen_ace = set(st.get("injected_ace_bullets") or [])
                    _neg_set = _negated_terms(user_input)
                    _pos_intent = strip_negated_clauses(user_input) or user_input
                    _ace_res = _ace_check([_pos_intent], current_intent=_pos_intent, limit=2, max_chars=280)
                    _fresh_alerts = [
                        a for a in (_ace_res.get("alerts") or [])
                        if str(a.get("bullet_id") or "") not in _seen_ace
                        and not (_neg_set and any(nw in str(a.get("rule", "")).lower() for nw in _neg_set if len(nw) >= 4))
                    ]
                    if _fresh_alerts:
                        _ace_lines = [
                            f"[ACE:{a.get('domain', 'general')}] {a.get('rule', '')}"
                            for a in _fresh_alerts[:2]
                            if a.get("rule")
                        ]
                        if _ace_lines:
                            _bids = [str(a["bullet_id"]) for a in _fresh_alerts[:2]]
                            def _commit_ace(_kept: str, _ab: list[str] = _bids) -> None:
                                st["injected_ace_bullets"] = list(dict.fromkeys(list(st.get("injected_ace_bullets") or []) + _ab))[-20:]
                            lane_b.append(("<omega_ace_sidecar>\n" + "\n".join(_ace_lines)[:280] + "\n</omega_ace_sidecar>", False, "xml_atomic", _commit_ace))
                except Exception as _exc:
                    _omega_swallow("router_ace_sidecar", _exc, hot=True)

            # DSH v5.23 GrepMem Lossless Log: append raw user turn for 95%+ exact post-compaction recall
            if len(user_input.strip()) >= 4:
                try:
                    from .dsh_engines import grepmem_append as _gm_append
                    _gm_append("user", user_input, session_id=conv_id)
                except Exception as _exc:
                    _omega_swallow("router_grepmem", _exc, hot=True)

            # DSH v5.23 Prospective Deadline Radar + Obsidian Two-Way Action Queue (once per session)
            if not is_trivial and not st.get("dsh_prospective_injected"):
                _prosp_parts: list[str] = []
                try:
                    from .dsh_contracts import format_prospective_injection as _dsh_prosp
                    _pi = _dsh_prosp(window_days=14)
                    if _pi:
                        _prosp_parts.append(_pi)
                except Exception as _exc:
                    _omega_swallow("router_dsh_prospective", _exc, hot=True)
                try:
                    from .obsidian import format_action_queue_injection as _obs_q
                    _oq = _obs_q()
                    if _oq:
                        _prosp_parts.append(_oq)
                except Exception as _exc:
                    _omega_swallow("router_obsidian_queue", _exc, hot=True)
                if _prosp_parts:
                    def _commit_prosp(_kept: str) -> None:
                        st["dsh_prospective_injected"] = True
                    lane_b.append(("\n".join(_prosp_parts), False, "xml_atomic", _commit_prosp))
                else:
                    st["dsh_prospective_injected"] = True

            # Lane A: Goal contract & pinned constraints (static session anchors)
            if "/goal" in user_input.lower():
                try:
                    from .goal_drive import format_goal_contract_injection as _goal_inject

                    _gi = _goal_inject(user_input)
                    if _gi:
                        lane_a.append((_gi, True, "goal_contract", None))
                    st["goal_active"] = True
                    st["goal_req"] = user_input[:1200]
                except Exception as _exc:
                    _omega_swallow("router_goal_contract", _exc, hot=True)

            if not is_trivial and not st.get("pinned_injected"):
                _pc_path = os.path.expanduser("~/.antigem/memory/pinned_constraints.json")
                if os.path.isfile(_pc_path):
                    try:
                        with open(_pc_path, encoding="utf-8") as _pcf:
                            _pc_list = json.load(_pcf)
                        if isinstance(_pc_list, list) and _pc_list:
                            def _commit_pinned(_kept: str) -> None:
                                st["pinned_injected"] = True
                            lane_a.append((f"<pinned_constraints count={len(_pc_list)} path=~/.antigem/memory/pinned_constraints.json />", True, "pinned", _commit_pinned))
                    except Exception as _exc:
                        _omega_swallow("router_pinned", _exc, hot=True)
                else:
                    st["pinned_injected"] = True

            if _verbose and not is_trivial:
                if not st.get("thinking_allocated"):
                    _ta = thinking_allocator.thinking_directive(user_input) if thinking_allocator else ""
                    if _ta:
                        def _commit_ta(_kept: str) -> None:
                            st["thinking_allocated"] = True
                        lane_b.append((_ta, False, "text", _commit_ta))
                if not st.get("self_model_injected"):
                    _sm = self_model.render_injection(limit=3, p=p)
                    if _sm:
                        def _commit_sm(_kept: str) -> None:
                            st["self_model_injected"] = True
                        lane_b.append((_sm, False, "xml_atomic", _commit_sm))
                    else:
                        st["self_model_injected"] = True
                _syn = synthesis_ledger.render_running(conv_id, limit=3, p=p)
                if _syn:
                    lane_b.append((_syn, False, "xml_atomic", None))

            # Personal Palantir Active Veto/Contradiction Radar (fires ONLY on high-stakes device/money proposals!)
            if re.search(r"\b(?:speed_mode|POWER_PERFORMANCE_MODE|perf_lock|device_config|pm\s+uninstall|pm\s+disable|real\s+money|live\s+trade|fund\s+wallet)\b", user_input, re.IGNORECASE):
                try:
                    from .palantir import palantir_check
                    _pc = palantir_check(user_input[:240], limit=2, paths=p)
                    _traps = _pc.get("contradictions_and_traps") or []
                    if _traps:
                        _t_txt = " | ".join(f"[{x['kind']}] {x['title']}" for x in _traps[:2])
                        lane_b.append((f'<palantir_alert risk="{_pc.get("risk_level", "WARN")}">{_t_txt}</palantir_alert>', False, "xml_atomic", None))
                except Exception as _exc:
                    _omega_swallow("router_palantir", _exc, hot=True)

            if _verbose and not is_trivial:
                if not st.get("depth_injected"):
                    def _commit_depth(_kept: str) -> None:
                        st["depth_injected"] = True
                    lane_b.append((depth_gate.depth_directive(user_input[:180]), True, "depth", _commit_depth))
                try:
                    from .attention_heads import route_attention_heads
                    _ah = route_attention_heads(user_input, tier=tier)
                    if _ah.get("active") and _ah.get("directive"):
                        lane_b.append((str(_ah["directive"]), True, "attention_heads", None))
                except Exception as _exc:
                    _omega_swallow("router_attention_heads", _exc, hot=True)
                # 1000x always-on bar on deep/systems/coding/strategy prompts
                # (anchor-exempt from the 2800-char eviction; <240 chars).
                if tier in ("deep", "max") or (
                    CODING_RX.search(user_input)
                    or APEX_STRATEGY_RX.search(user_input)
                    or DEEP_RESEARCH_RX.search(user_input)
                    or DEBUG_RX.search(user_input)
                ):
                    lane_b.append((OMEGA_1000X_BAR, True, "omega_1000x_bar", None))

            # Still silently record explicit user pushbacks to negative_constraints.json (zero prompt spam)
            try:
                from .non_consensus_v2 import auto_capture_pushback
                auto_capture_pushback(user_input, paths=p)
            except Exception as _exc:
                _omega_swallow("router_hard_vetoes", _exc, hot=True)

            if not is_trivial:
                try:
                    from pathlib import Path as _Path
                    from .auto_intent import run_auto_intent
                    _ai = run_auto_intent(
                        user_input,
                        conv_id=conv_id,
                        state_dir=_Path(p.state_dir),
                        live_network=False,
                        timeout_sec=2.0,
                    )
                    if _ai.get("context_block"):
                        lane_b.append((str(_ai["context_block"]), True, "auto_intent", None))
                except Exception as _ai_exc:
                    _omega_swallow("router_auto_intent", _ai_exc, hot=True)
                    lane_b.append((
                        f'<omega_auto_error intent="router_hook">[OMEGA_AUTO_ERROR] auto_intent crashed: {type(_ai_exc).__name__}: {_ai_exc}</omega_auto_error>',
                        True,
                        "auto_error",
                        None,
                    ))

        import hashlib as _hl
        seen_hashes = list(st.get("injected_hashes") or [])
        filtered: list[str] = []
        budget = 2800
        for part, flagged_anchor, kind, commit_cb in lane_a + lane_b:
            is_anchor = _is_anchor_part(part, flagged_anchor)
            hsh = _hl.sha1(part.encode("utf-8", errors="ignore")).hexdigest()[:12]
            if not is_anchor and hsh in seen_hashes:
                continue
            emitted = part
            if not is_anchor:
                if budget <= 0:
                    continue
                if len(part) > budget:
                    if kind == "xml_items":
                        trimmed, _ = _trim_xml_item_block(part, budget)
                        if not trimmed:
                            continue
                        emitted = trimmed
                    elif kind == "xml_atomic":
                        # Never slice XML mid-tag; defer whole block to a future turn.
                        continue
                    else:
                        if budget < 16:
                            continue
                        emitted = part[: max(0, budget - 3)].rstrip() + "..."
                        if not emitted or len(emitted) > budget:
                            continue
                budget -= len(emitted)
                emitted_hsh = _hl.sha1(emitted.encode("utf-8", errors="ignore")).hexdigest()[:12]
                if emitted_hsh not in seen_hashes:
                    seen_hashes.append(emitted_hsh)
            filtered.append(emitted)
            if callable(commit_cb):
                commit_cb(emitted)

        st["injected_hashes"] = seen_hashes[-32:]
        if is_new_user_msg or compacted_now or tools_just_injected or _kv_warn or filtered:
            try:
                atomic_json_write(st_path, st)
            except Exception as _exc:
                _omega_swallow("router", _exc, hot=True)
        if not filtered:
            return {}
        return {"injectSteps": [{"systemMessage": {"systemMessage": "\n".join(filtered)}}]}

    return locked_file_op(st_path + ".lock", _run_locked)


# Host-hook alias: AntiGem's PreInvocation hook name for the same router entry.
route_pre_invocation = route_invocation


thinking_allocator = None  # optional test override; _allocate_thinking is primary
