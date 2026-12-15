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
    r"\b(?:deep\s+research|dig\s+deep|full\s+breakdown|investigate\s+deeply|absolute\s+ceiling|eye\s+of\s+god|research\s+everything|comprehensive\s+research|hyperresearch)\b",
    re.IGNORECASE,
)
FAST_RESEARCH_RX = re.compile(
    r"\b(?:research\s+(?:this|how|what)|look\s+up\s+online|check\s+online|search\s+online|what'?s\s+new\s+in|release\s+date\s+of|current\s+price\s+of)\b",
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


def _kv_switch_warning(conv_id: str, st: dict[str, Any]) -> str:
    """One-time per-conversation check: warn if the transcript shows a mid-chat model switch."""
    st["kv_checked"] = True
    tfile = os.path.expanduser(
        f"~/.gemini/antigravity-cli/brain/{conv_id}/.system_generated/logs/transcript.jsonl"
    )
    if not os.path.isfile(tfile):
        return ""
    try:
        with open(tfile, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 200_000))
            tail = f.read().decode("utf-8", "ignore")
        models = set(re.findall(r'"model"\s*:\s*"([^"]+)"', tail))
        if len(models) > 1:
            return (
                "[Omega->KV] WARNING: mid-chat model switch detected ("
                + ", ".join(sorted(models)[:4])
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
                "Also chain `omega deep-harvest \"<topic>\" --pages 500` + `omega expert \"<topic>\" --acquire --markdown`."
            ),
        })
    elif FAST_RESEARCH_RX.search(txt):
        routes.append({
            "intent": "FAST_RESEARCH",
            "directive": (
                "[Omega->FAST] Run `omega crawl \"<topic>\" --query-only` (<5ms, 0 tokens) and `omega research \"<topic>\"` "
                "(native CN 红米K70/澎湃OS/触控采样率 & RU practitioner expansion) before `search_web` (cap <=2 gap-fills; never obvious English spam)."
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

    return routes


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


def _match_installed_skills(user_input: str, *, limit: int = 3) -> list[dict[str, Any]]:
    """Lightweight live skill matcher over installed ``~/.gemini/config/skills/``.

    Replaces the dead ``SkillForge(paths).match_skills(...)`` call (SkillForge
    was ``None`` at module bottom, so every call raised a silent TypeError
    swallowed by the surrounding try/except). Deterministic: scores each
    installed skill's name + SKILL.md head by token overlap with the input,
    returns matching cards (``skill_id``/``utility_score``/``procedure``)
    sorted by ``(-score, skill_id)``. Zero ``NoneType`` TypeError possible:
    missing/unreadable skill dirs simply yield no cards.
    """
    skills_root = os.path.expanduser("~/.gemini/config/skills")
    if not os.path.isdir(skills_root):
        return []
    raw = (user_input or "").lower()
    tokens: set[str] = set(re.findall(r"[a-z0-9][a-z0-9_-]*", raw))
    for tok in list(tokens):
        tokens.update(p for p in tok.split("-") if len(p) >= 3)
    tokens.discard("")
    # Keyword bridges for the three installed umbrella skills, so everyday
    # phrasing matches even when SKILL.md wording differs.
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
    try:
        entries = sorted(os.listdir(skills_root))
    except OSError:
        return []
    for name in entries:
        skill_dir = os.path.join(skills_root, name)
        if not os.path.isdir(skill_dir):
            continue
        head = ""
        md_path = os.path.join(skill_dir, "SKILL.md")
        if os.path.isfile(md_path):
            try:
                with open(md_path, encoding="utf-8", errors="ignore") as fh:
                    head = fh.read(3000)
            except OSError as _exc:
                _omega_swallow(f"router_match_skill_{name}", _exc, hot=True)
                head = ""
        searchable = f"{name} {name.replace('-', ' ')} {head}".lower()
        score = sum(1 for t in tokens if len(t) >= 3 and t in searchable)
        score += 2 * sum(1 for t in tokens if t in keyword_bridge.get(name, set()))
        score += 3 * sum(1 for t in name.split("-") if t in tokens)
        if score <= 0:
            continue
        description = ""
        for line in head.splitlines():
            stripped = line.strip()
            if stripped.lower().startswith("description:"):
                description = stripped.split(":", 1)[1].strip().strip('"').strip("'")
                break
        procedure = (description or " ".join(head.split())[:240] or name)[:240]
        scored.append((score, name, {
            "skill_id": name,
            "utility_score": min(0.99, 0.55 + 0.08 * score),
            "procedure": procedure,
        }))
    scored.sort(key=lambda item: (-item[0], item[1]))
    cap = max(0, int(limit))
    return [card for _, _, card in scored[:cap]]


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

    terms = [w for w in tokenize_multilingual(user_input, min_latin=3, min_cjk=2, max_tokens=10) if w.lower() not in JIT_STOP]
    inferred_fam = infer_task_family(user_input)
    syns: list[str] = []
    for rx, syn, _ in JIT_SYNONYMS:
        if rx.search(user_input) and syn not in terms and syn not in syns:
            syns.append(syn)
    # Keep real user terms in the top-5 query; synonyms only fill remaining slots.
    terms = list(dict.fromkeys(terms + syns))
    if not terms:
        return "", [], []

    query = safe_fts_query(" ".join(terms[:5]), mode="OR", max_terms=5)
    try:
        kf = KnowledgeFabric(paths)
        hits = kf.graph_search(query, task_family=inferred_fam, caller_ring=R2_WORKSPACE, hops=1, limit=4)
    except Exception:
        hits = []
    try:
        skills = _match_installed_skills(user_input, limit=3)
    except Exception:
        skills = []

    hits = [h for h in hits if h["key"] not in ex_keys][:3]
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
                    scars = [dict(r) for r in srows if f"scar/{r['ep_id']}" not in ex_keys]
        except Exception:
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
            entry = f"- [{s['skill_id']}|u={s['utility_score']:.2f}] {s['procedure'].replace(chr(10), ' ')[:160]}"
            if sused + len(entry) + 1 > 380:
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


def route_invocation(payload: dict[str, Any], paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Stateful KV-cache-safe hook router + Lossless Post-Compact Anchor + Scoped JIT Hydrator."""
    p = paths or get_paths()
    user_input = strip_expansion_blocks(str(payload.get("lastUserInput") or ""))
    conv_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(payload.get("conversationId") or "default"))[:48] or "default"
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

    # P0 FIX: ALWAYS check post-compact anchor BEFORE user_input dedup!
    # Compaction happens mid-turn while lastUserInput is unchanged; previously dedup skipped restore!
    anchor_msg = maybe_post_compact_message(conv_id, p)
    compacted_now = bool(anchor_msg)

    if not user_input and not compacted_now:
        return {}

    msg_hash = hashlib.sha256(user_input.encode("utf-8")).hexdigest()[:16] if user_input else ""
    st_path = os.path.join(p.state_dir, f"{conv_id}_router.json")

    def _run_locked() -> dict[str, Any]:
        st: dict[str, Any] = {
            "last_msg_hash": "",
            "injected_keys": [],
            "injected_skills": [],
            "injected_intents": [],
            "injected_crystals": [],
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
            st["kv_checked"] = False

        parts: list[str] = []
        if anchor_msg:
            parts.append(anchor_msg)

        # Vibe shield (every turn, <2ms): frustration halt + hard 5% quota floor.
        try:
            _vibe_mod = _load_exocortex_sibling("vibe_shield")
            if _vibe_mod is not None and user_input:
                _fr = _vibe_mod.detect_frustration(user_input)
                if isinstance(_fr, dict) and _fr.get("halt_blind_edits"):
                    _sigs = ", ".join(str(s) for s in (_fr.get("signals") or []))
                    parts.insert(0, (
                        f"<vibe_frustration_halt>Frustration score {_fr.get('score')} "
                        f"({_fr.get('level')}): halt blind edits — restate the spec and "
                        f"confirm before editing. Signals: {_sigs}</vibe_frustration_halt>"
                    ))
            if _vibe_mod is not None and _om_guard_ok():
                _quota = _vibe_mod.check_quota_floor()
                _banner = str(_quota.get("router_banner") or "") if isinstance(_quota, dict) else ""
                if _banner:
                    parts.insert(0, _banner)
        except Exception as _exc:
            _omega_swallow("router_vibe_shield", _exc, hot=True)

        # Critical runtime alerts BEFORE optional background mirror blocks:
        # <self_heal_alert> (with <vibe_frustration_halt> / <quota_floor_guard> above)
        # must never be truncated by <live_mind_mirror> or <observational_memory>.
        if bool(user_input) and (st.get("last_msg_hash") != msg_hash):
            try:
                from .self_heal import build_friction_alert as _early_friction

                _alert_txt, _new_fts = _early_friction(
                    conv_id,
                    last_seen_ts=int(st.get("last_friction_ts") or 0),
                    paths=p,
                )
                if _alert_txt:
                    parts.append(_alert_txt)
                    st["last_friction_ts"] = _new_fts
            except Exception as _exc:
                _omega_swallow("router_self_heal_early", _exc, hot=True)

        # Always guarantee live tool visibility on Turn 1 and immediately after every /compact (KV-cache static!)
        tools_just_injected = False
        if not st.get("tools_injected") and (bool(user_input) or compacted_now):
            try:
                _tm = get_live_tool_manifest(p)
                if _tm:
                    parts.append(_tm)
                    st["tools_injected"] = True
                    tools_just_injected = True
            except Exception as _exc:
                _omega_swallow("router_tools", _exc, hot=True)

        # Inject live Scroll-Vision & Clipboard Mind Mirror once per chat + post-compact in stock AntiGem too!
        # Only for the real live state dir (never custom OmegaPaths tests without OMEGA_HOME).
        if not st.get("profile_injected") and (bool(user_input) or compacted_now) and _live_background_ok(p):
            try:
                _mm_candidates: list[str] = []
                if os.environ.get("OMEGA_SHARED_ROOT"):
                    _mm_candidates.append(os.path.join(os.environ["OMEGA_SHARED_ROOT"], "mind", "MIND_MODEL.md"))
                elif not os.environ.get("OMEGA_HOME"):
                    _mm_candidates.append("/sdcard/Documents/OmegaVault/omega_shared/mind/MIND_MODEL.md")
                _mm_candidates.append(os.path.join(p.omega_home, "mind", "MIND_MODEL.md"))
                for _mfp in _mm_candidates:
                    if os.path.isfile(_mfp):
                        with open(_mfp, encoding="utf-8", errors="replace") as _mf:
                            _mtxt = _mf.read(800).strip()
                        if _mtxt:
                            parts.append(f"<live_mind_mirror>\n{_mtxt}\n</live_mind_mirror>")
                        break
                st["profile_injected"] = True
            except Exception as _exc:
                _omega_swallow("router_mind_mirror", _exc, hot=True)

        # Observational memory block on Turn 1 / post-compact (isolated-test guarded).
        if not st.get("om_injected") and (bool(user_input) or compacted_now) and _live_background_ok(p):
            try:
                _om_mod = _load_exocortex_sibling("observational_memory")
                if _om_mod is not None:
                    _om_block = _om_mod.render_cache_stable_block(max_chars=550)
                    if _om_block:
                        parts.append(_om_block)
                        st["om_injected"] = True
            except Exception as _exc:
                _omega_swallow("router_om_block", _exc, hot=True)

        is_new_user_msg = bool(user_input) and (st.get("last_msg_hash") != msg_hash)
        if not is_new_user_msg:
            # Mid-turn: if a tool just hit a wall, immediately inject the 6-rung $0 Bypass Ladder!
            try:
                from .cognitive_kernel import render_bypass_ladder
                _bl = render_bypass_ladder(conv_id, paths=p)
                if _bl:
                    parts.append(_bl)
            except Exception as _exc:
                _omega_swallow("router_bypass_ladder", _exc, hot=True)
            # Mid-turn compaction recovery: re-inject profile + open commitments even when lastUserInput is unchanged!
            if compacted_now:
                if not st.get("profile_injected"):
                    pass  # user_profile archived
                    st["profile_injected"] = True
                try:
                    from .cognitive_kernel import render_open_commitments
                    _oc_mid = render_open_commitments(conv_id, paths=p)
                    if _oc_mid:
                        parts.append(_oc_mid)
                except Exception as _exc:
                    _omega_swallow("router_compact_commitments", _exc, hot=True)
        # Deliver pending background semantic intent-drift steer even mid-turn (one-shot, 0ms cost)
        try:
            from .session_monitor import consume_drift_alert as _consume_drift

            _drift_msg = _consume_drift(conv_id, paths=p)
            if _drift_msg:
                parts.append(_drift_msg)
        except Exception as _exc:
            _omega_swallow("router_drift_alert", _exc, hot=True)

        if is_new_user_msg:
            st["last_msg_hash"] = msg_hash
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
                if _oc:
                    parts.append(_oc)
            except Exception as _exc:
                _omega_swallow("router_cog_reset", _exc, hot=True)
            _verbose = os.environ.get("OMEGA_VERBOSE_ROUTER", "1") != "0"
            if _verbose:
                seen_intents = set(st.get("injected_intents") or [])
                routes = [r for r in classify_user_intent(user_input) if r["intent"] not in seen_intents][:2]
                if routes:
                    parts.append("\n".join(r["directive"] for r in routes))
                    st["injected_intents"] = list(seen_intents | {r["intent"] for r in routes})[-20:]

                jit_txt, new_keys, new_skills = jit_hydrate_memories(
                    user_input,
                    p,
                    exclude_keys=set(st.get("injected_keys") or []),
                    exclude_skills=set(st.get("injected_skills") or []),
                )
                if jit_txt:
                    parts.append(jit_txt)
                    st["injected_keys"] = list(dict.fromkeys(list(st.get("injected_keys") or []) + new_keys))[-40:]
                    st["injected_skills"] = list(dict.fromkeys(list(st.get("injected_skills") or []) + new_skills))[-20:]

            # Executable procedural crystals: surface on trigger match (always, not only _verbose),
            # de-duped per compaction window via st["injected_crystals"] (<2ms warm regex match).
            try:
                from .skill_crystal import match_crystals, render_crystal_injection

                _seen_crystals = set(st.get("injected_crystals") or [])
                _cm = match_crystals(user_input, limit=2, paths=p, exclude_keys=_seen_crystals)
                if _cm:
                    _ct = render_crystal_injection(user_input, limit=2, paths=p, exclude_keys=_seen_crystals)
                    if _ct:
                        parts.append(_ct)
                        st["injected_crystals"] = list(
                            dict.fromkeys(list(_seen_crystals) + [str(c["key"]) for c in _cm])
                        )[-20:]
            except Exception as _exc:
                _omega_swallow("router_crystals", _exc, hot=True)

            # Meta AI Proactive Memory Sidecar + ACE bi-temporal playbook (<2ms warm FTS5, deduped per compaction window)
            try:
                from .ace_sidecar import proactive_check as _ace_check

                _seen_ace = set(st.get("injected_ace_bullets") or [])
                _ace_res = _ace_check([user_input], current_intent=user_input, limit=2, max_chars=280)
                _fresh_alerts = [
                    a for a in (_ace_res.get("alerts") or [])
                    if str(a.get("bullet_id") or "") not in _seen_ace
                ]
                if _fresh_alerts:
                    _ace_lines = [
                        f"[ACE:{a.get('domain', 'general')}] {a.get('rule', '')}"
                        for a in _fresh_alerts[:2]
                        if a.get("rule")
                    ]
                    if _ace_lines:
                        parts.append("<omega_ace_sidecar>\n" + "\n".join(_ace_lines)[:280] + "\n</omega_ace_sidecar>")
                        st["injected_ace_bullets"] = list(
                            dict.fromkeys(list(_seen_ace) + [str(a["bullet_id"]) for a in _fresh_alerts[:2]])
                        )[-20:]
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
            if not st.get("dsh_prospective_injected"):
                try:
                    from .dsh_contracts import format_prospective_injection as _dsh_prosp
                    _pi = _dsh_prosp(window_days=14)
                    if _pi:
                        parts.append(_pi)
                except Exception as _exc:
                    _omega_swallow("router_dsh_prospective", _exc, hot=True)
                try:
                    from .obsidian import format_action_queue_injection as _obs_q
                    _oq = _obs_q()
                    if _oq:
                        parts.append(_oq)
                except Exception as _exc:
                    _omega_swallow("router_obsidian_queue", _exc, hot=True)
                st["dsh_prospective_injected"] = True

            # One-time user profile + shared OpenCode/AGY pinned_constraints digest (never repeated turns 2+)
            if not st.get("profile_injected"):
                pass  # user_profile archived
                st["profile_injected"] = True
            if not st.get("pinned_injected"):
                _pc_path = os.path.expanduser("~/.antigem/memory/pinned_constraints.json")
                if os.path.isfile(_pc_path):
                    try:
                        with open(_pc_path, encoding="utf-8") as _pcf:
                            _pc_list = json.load(_pcf)
                        if isinstance(_pc_list, list) and _pc_list:
                            parts.append(f"<pinned_constraints count={len(_pc_list)} path=~/.antigem/memory/pinned_constraints.json />")
                    except Exception as _exc:
                        _omega_swallow("router_pinned", _exc, hot=True)
                st["pinned_injected"] = True

            # /goal 5-Gate contract: inject compact requirements + persist the full
            # objective in conversation state so stop_verify can audit GOAL_COMPLETE.
            if "/goal" in user_input.lower():
                try:
                    from .goal_drive import format_goal_contract_injection as _goal_inject

                    _gi = _goal_inject(user_input)
                    if _gi:
                        parts.append(_gi)
                    st["goal_active"] = True
                    st["goal_req"] = user_input[:1200]
                except Exception as _exc:
                    _omega_swallow("router_goal_contract", _exc, hot=True)

            if _verbose:
                if not st.get("thinking_allocated"):
                    _ta = thinking_allocator.thinking_directive(user_input) if thinking_allocator else ""
                    if _ta:
                        parts.append(_ta)
                        st["thinking_allocated"] = True
                if not st.get("self_model_injected"):
                    _sm = self_model.render_injection(limit=3, p=p)
                    if _sm:
                        parts.append(_sm)
                        st["self_model_injected"] = True
                _syn = synthesis_ledger.render_running(conv_id, limit=3, p=p)
                if _syn:
                    parts.append(_syn)

            # Personal Palantir Active Veto/Contradiction Radar (fires ONLY on high-stakes device/money proposals!)
            if re.search(r"\b(?:speed_mode|POWER_PERFORMANCE_MODE|perf_lock|device_config|pm\s+uninstall|pm\s+disable|real\s+money|live\s+trade|fund\s+wallet)\b", user_input, re.IGNORECASE):
                try:
                    from .palantir import palantir_check
                    _pc = palantir_check(user_input[:240], limit=2, paths=p)
                    _traps = _pc.get("contradictions_and_traps") or []
                    if _traps:
                        _t_txt = " | ".join(f"[{x['kind']}] {x['title']}" for x in _traps[:2])
                        parts.append(f"<palantir_alert risk=\"{_pc.get('risk_level','WARN')}\">{_t_txt}</palantir_alert>")
                except Exception as _exc:
                    _omega_swallow("router_palantir", _exc, hot=True)

            # Minimal uncaged harness (ETH Zurich / MSRA Freehand): keep noisy XML cages opt-in only!
            if _verbose:
                _alloc = thinking_allocator.allocate_thinking(user_input) if thinking_allocator else {}
                if _alloc.get("tier") != "trivial" and not st.get("depth_injected"):
                    parts.append(depth_gate.depth_directive(user_input[:180]))
                    st["depth_injected"] = True
                if _alloc.get("tier") != "trivial":
                    try:
                        from .attention_heads import route_attention_heads
                        _ah = route_attention_heads(user_input, tier=str(_alloc.get("tier") or "standard"))
                        if _ah.get("active") and _ah.get("directive"):
                            parts.append(str(_ah["directive"]))
                    except Exception as _exc:
                        _omega_swallow("router_attention_heads", _exc, hot=True)
            # Still silently record explicit user pushbacks to negative_constraints.json (zero prompt spam)
            try:
                from .non_consensus_v2 import auto_capture_pushback
                if is_new_user_msg:
                    auto_capture_pushback(user_input, paths=p)
            except Exception as _exc:
                _omega_swallow("router_hard_vetoes", _exc, hot=True)

            if is_new_user_msg:
                try:
                    from pathlib import Path as _Path
                    from .auto_intent import run_auto_intent
                    _ai = run_auto_intent(
                        user_input,
                        conv_id=conv_id,
                        state_dir=_Path(p.state_dir),
                        timeout_sec=9.0,
                    )
                    if _ai.get("context_block"):
                        parts.append(str(_ai["context_block"]))
                except Exception as _ai_exc:
                    _omega_swallow("router_auto_intent", _ai_exc, hot=True)
                    parts.append(
                        f'<omega_auto_error intent="router_hook">[OMEGA_AUTO_ERROR] auto_intent crashed: {type(_ai_exc).__name__}: {_ai_exc}</omega_auto_error>'
                    )

            # <self_heal_alert> is built early (before mirror blocks) — see above.

        if is_new_user_msg or compacted_now or tools_just_injected:
            try:
                atomic_json_write(st_path, st)
            except Exception as _exc:
                _omega_swallow("router", _exc, hot=True)

        import hashlib as _hl
        seen_hashes = list(st.get("injected_hashes") or [])
        filtered: list[str] = []
        budget = 2800
        for part in parts:
            is_anchor = (
                "[Omega Lossless Anchor" in part
                or "[Omega Goal State" in part
                or "<omega_goal_contract" in part
                or "<omega_tools" in part
                or "<omega_drift_monitor" in part
                or "<omega_auto_intent" in part
                or "<omega_auto_error" in part
                or "<depth_contract" in part
                or "<attention_heads_max" in part
                or "<vibe_frustration_halt" in part
                or "<quota_floor_guard" in part
            )
            hsh = _hl.sha1(part.encode("utf-8", errors="ignore")).hexdigest()[:12]
            if not is_anchor and hsh in seen_hashes:
                continue
            if not is_anchor:
                if budget <= 0:
                    continue
                if len(part) > budget:
                    part = part[: max(64, budget - 3)].rstrip() + "..."
                budget -= len(part)
                seen_hashes.append(hsh)
            filtered.append(part)
        if seen_hashes != list(st.get("injected_hashes") or []):
            st["injected_hashes"] = seen_hashes[-32:]
            try:
                atomic_json_write(st_path, st)
            except Exception as _exc:
                _omega_swallow("router", _exc, hot=True)
        if not filtered:
            return {}
        return {"injectSteps": [{"systemMessage": {"systemMessage": "\n".join(filtered)}}]}

    return locked_file_op(st_path + ".lock", _run_locked)
thinking_allocator = None  # archived to legacy
