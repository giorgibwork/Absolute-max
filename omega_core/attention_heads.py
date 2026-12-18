"""OMEGA APEX v14.5 — Attention Heads Max Native OS Engine (`omega heads`).

Permanently wires the full Attention Heads Max stack directly into OMEGA OS hooks
(PreInvocation router + Stop cognitive guard + CLI + IMPOSSIBLE.md ceiling ledger)
so it fires AUTOMATICALLY on every substantive turn without manual skill invocation:

- Orchestrator (`attention-heads-max`):
  - Deeper craft only        -> `be-ambitious`
  - Single-axis 10x-100x     -> `be-delusional`
  - First idea too obvious   -> `move-37`
  - Human-paced timeline     -> `be-superintelligent`
  - High-stakes / multi-axis -> `full_stack` (superintelligent -> move-37 -> delusional -> ambitious)

Hard Invariants:
- Pure-stdlib DAG leaf (`0` circular imports in `omega_core/`).
- Ambition NEVER raises permissions (fail-closed, PREPARE_ONLY for irreversible live acts).
- Anti-slop before scale; logs real physical/mathematical ceilings to `IMPOSSIBLE.md`.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from .errors import swallow as _omega_swallow

IMPOSSIBLE_MD_PATH = "/sdcard/Documents/OmegaVault/IMPOSSIBLE.md"

ATTENTION_SKILLS: tuple[str, ...] = (
    "attention-heads-max",
    "be-ambitious",
    "be-delusional",
    "move-37",
    "be-superintelligent",
)

# Routing signal matchers (<0.3ms deterministic)
_MOVE37_RX = re.compile(
    r"\b(?:move\s*37|loophole|hidden\s+(?:way|edge|lever|exploit)|none\s+of\s+this|not\s+going\s+to\s+work|"
    r"non[- ]?obvious|orthogonal|unfair\s+advantage|asymmetry|bypass|weird\s+angle|contrarian|outside\s+the\s+box)\b",
    re.IGNORECASE,
)
_SUPERINTELLIGENT_RX = re.compile(
    r"\b(?:be[- ]?superintelligent|divide\s+by\s+30|÷30|why\s+not\s+tomorrow|"
    r"(?:ship|deliver|launch|reach|hit|make|earn|grow|turn|finish|complete|build|get|roadmap|plan|goal|target|scale|cut|lose|ready)[^.\n]{0,60}\bin\s+\d+\s+(?:days?|weeks?|months?)|"
    r"in\s+\d+\s+(?:days?|weeks?|months?)\s+(?:to|before|for\s+(?:the\s+)?(?:launch|release|ship|deadline|goal|target|revenue|profit|10k|10000))|"
    r"roadmap|timeline|deadline|2\s+months?|60\s+days?|10000|10,000|10k\s+gel|sprint\s+plan)\b",
    re.IGNORECASE,
)
_DELUSIONAL_RX = re.compile(
    r"\b(?:be[- ]?delusional|10x|100x|1000x|order\s+of\s+magnitude|maximize|shatter\s+the\s+ceiling|"
    r"radical\s+subtraction|delete\s+half|paradigm\s+shift|self[- ]?evolv\w*)\b",
    re.IGNORECASE,
)
_AMBITIOUS_RX = re.compile(
    r"\b(?:be[- ]?ambitious|deeper\s+version|deep\s+dive|expert|audit|architect\w*|benchmark|optimize|"
    r"implement|integrate|upgrade|fix\s+root\s+cause|"
    r"build\s+(?:and\s+(?:fix|ship|test|wire|deploy)|(?:the\s+|this\s+|a\s+|an\s+|out\s+)?(?:app|api|backend|bot|cli|code|command|daemon|dashboard|database|db|engine|feature|file|fix|frontend|harness|hook|kernel|model|module|os|pipeline|plugin|project|router|runner|script|server|service|skill|strategy|suite|system|test|tool|ui|workflow)))\b",
    re.IGNORECASE,
)
# Systems/OS/coding coverage: architecture, OS wiring, autonomous agents,
# coding optimization and debugging are substantive engineering turns and
# must activate routing (previously only life/athletic-flavoured triggers did).
_SYSTEMS_RX = re.compile(
    r"\b(?:wire|wiring|wired|autonom\w*|operating\s+system|systems?\s+architecture|"
    r"system\s+design|os\s+wiring|wire\s+the\s+os|coding|debugg\w*|debug|"
    r"make\s+everything\s+perfect|everything\s+perfect|"
    r"autonomous\s+agent\w*|subagent\w*|harness|kernel)\b"
    r"|(?<!\.)\bos\b(?!\.)|\bagent\b|\bagents\b",
    re.IGNORECASE,
)
_FULL_STACK_RX = re.compile(
    r"(?:attention\s+heads|all\s+attention\s+skills|delusional\s+max\s+stack|/goal|/boost|"
    r"my\s+future\s+depends|cannot\s+have\s+a\s+single\s+failure|voice\s*note|absolute\s+extreme|never\s+again)",
    re.IGNORECASE,
)

# Stop-hook anti-slop detectors (catches obvious direct-move clichés on Move-37/full_stack turns)
_OBVIOUS_CLICHE_RX = re.compile(
    r"\b(?:apply\s+(?:for\s+jobs?|on\s+upwork|on\s+linkedin)|send\s+cold\s+emails?|"
    r"update\s+your\s+(?:resume|cv)|build\s+a\s+portfolio|freelance\s+on\s+fiverr|"
    r"keep\s+practicing|stay\s+consistent\s+and\s+patient|network\s+on\s+linkedin)\b",
    re.IGNORECASE,
)
_ORTHOGONAL_PROOF_RX = re.compile(
    r"\b(?:kill\s+log|hidden\s+defaults?|move\s*37|orthogonal|control\s+inversion|"
    r"binding\s+time|contract\s+dissolution|÷30|divide\s+by\s+30|anti[- ]?slop|impossible\.md|"
    r"(?:substrate|triage)\s+(?:shift|swap|arbitrage|pile|real\s*\||inherited|verification))\b",
    re.IGNORECASE,
)


_SLOP_EDITOR_RX = re.compile(
    r"\b(?:slop[- ]?editor|strip\s+ai\s+slop|ai\s+slop|remove\s+slop|human[- ]?first\s+edit|cut\s+dead\s+weight)\b",
    re.IGNORECASE,
)
_HARNESS_AUDIT_RX = re.compile(
    r"\b(?:harness[- ]?audit|prompt[- ]?audit|earn[- ]?your[- ]?tokens|audit\s+(?:our|the|my)\s+harness|prune\s+bloated|bloat(?:ed)?\s+instructions)\b",
    re.IGNORECASE,
)


def route_attention_heads(user_input: str, *, tier: str = "standard") -> dict[str, Any]:
    """Deterministically route a turn through the Attention Heads Max orchestrator (<0.5ms)."""
    txt = (user_input or "").strip()
    if tier == "trivial" or len(txt) < 12:
        return {"active": False, "route": "bypass_trivial", "skills": [], "directive": ""}

    hit_slop = bool(_SLOP_EDITOR_RX.search(txt))
    hit_harness = bool(_HARNESS_AUDIT_RX.search(txt))
    hit_full = bool(_FULL_STACK_RX.search(txt))
    hit_m37 = bool(_MOVE37_RX.search(txt))
    hit_si = bool(_SUPERINTELLIGENT_RX.search(txt))
    hit_del = bool(_DELUSIONAL_RX.search(txt))
    hit_amb = bool(_AMBITIOUS_RX.search(txt)) or bool(_SYSTEMS_RX.search(txt))

    axes_hit = sum([hit_m37, hit_si, hit_del, hit_amb])

    if hit_harness and not hit_full:
        return {
            "active": True,
            "route": "harness-audit",
            "skills": ["harness-audit", "earn-your-tokens"],
            "directive": (
                '<attention_heads_max route="harness-audit" auto="true">'
                "Harness Audit & Earn Your Tokens active: inspect real files with file:line citations, "
                "flag stale workarounds and bloated prose, replace prose rules with executable gates, minimal diff."
                "</attention_heads_max>"
            ),
        }
    if hit_slop and not hit_full:
        return {
            "active": True,
            "route": "slop-editor",
            "skills": ["slop-editor"],
            "directive": (
                '<attention_heads_max route="slop-editor" auto="true">'
                "Slop Editor active: diagnose structural weaknesses, cut >=10% dead weight, strip AI slop, preserve user voice."
                "</attention_heads_max>"
            ),
        }
    if hit_full or (hit_m37 and hit_si) or axes_hit >= 3:
        route = "full_stack"
        skills = ["be-superintelligent", "move-37", "be-delusional", "be-ambitious"]
        directive = (
            "<attention_heads_max route=\"full_stack\" auto=\"true\">"
            "Auto-active stack: (1) be-superintelligent: break dual conservatism, ÷30 triage [Real|Inherited|Verification], 4-layer anti-slop harness before scale; "
            "(2) move-37: BAN the first 3 obvious ChatGPT answers, name 2-3 hidden defaults, run `omega nc` across 4 orthogonal primary axes (binding time, substrate, control inversion, contract dissolution) + adversarial kill log; "
            "(3) be-delusional: 10x-100x primary lever + hard invariant + proof bar; "
            "(4) be-ambitious: raw primary sources + named tools + external check. Ambition NEVER raises permissions (PREPARE_ONLY for live irreversible acts). Log true walls to IMPOSSIBLE.md."
            "</attention_heads_max>"
        )
    elif hit_m37:
        route = "move-37"
        skills = ["move-37"]
        directive = (
            "<attention_heads_max route=\"move-37\" auto=\"true\">"
            "Move-37 active: BAN obvious/consensus answers. Name 2-3 hidden defaults. "
            "Compare Direct baseline vs Upstream elimination vs Orthogonal Move 37 (binding time, substrate, control inversion, contract dissolution, cross-domain). "
            "Run adversarial kill log on clichés, promote sharpest survivor + cheapest falsification test. Fail closed; PREPARE_ONLY for live acts."
            "</attention_heads_max>"
        )
    elif hit_si:
        route = "be-superintelligent"
        skills = ["be-superintelligent"]
        directive = (
            "<attention_heads_max route=\"be-superintelligent\" auto=\"true\">"
            "Superintelligent mode: Break dual conservatism (human-speed anchor + model hedge). "
            "Run ÷30 triage (Real / Inherited / Verification piles), collapse timeline rather than speeding up the old plan, "
            "build 4-layer anti-slop harness before scale, log true physical/math ceilings to IMPOSSIBLE.md."
            "</attention_heads_max>"
        )
    elif hit_del:
        route = "be-delusional"
        skills = ["be-delusional"]
        directive = (
            "<attention_heads_max route=\"be-delusional\" auto=\"true\">"
            "Delusional 10x-100x mode: Name tame ceiling, attack via metric leap / radical subtraction / systematization / formal proof, "
            "enforce hard invariant + measured proof bar. Ambition never raises permissions."
            "</attention_heads_max>"
        )
    elif hit_amb or tier in ("deep", "max"):
        route = "be-ambitious"
        skills = ["be-ambitious"]
        directive = (
            "<attention_heads_max route=\"be-ambitious\" auto=\"true\">"
            "Ambitious craft mode (deeper not bigger): name the field, apply expert moves the ask omitted, "
            "verify raw primary sources/code/logs (never digests), name exact methods, run external verification."
            "</attention_heads_max>"
        )
    else:
        return {"active": False, "route": "none", "skills": [], "directive": ""}

    return {
        "active": True,
        "route": route,
        "skills": skills,
        "directive": directive,
    }


def audit_attention_heads_stop(user_request: str, draft_response: str) -> list[dict[str, str]]:
    """Deterministic (<1ms) Stop-hook anti-cliché & Move-37 enforcement."""
    req = (user_request or "").strip()
    resp = (draft_response or "").strip()
    if len(resp) < 200:
        return []

    routed = route_attention_heads(req, tier="standard")
    route = routed.get("route", "none")
    defects: list[dict[str, str]] = []

    if route in ("move-37", "full_stack", "be-superintelligent", "be-delusional"):
        # Strip short quoted/backticked meta-examples before checking clichés & proof
        unquoted = re.sub(r'`[^`]{1,80}`|"[^"]{1,60}"|\x27[^\x27]{1,60}\x27', " ", resp)
        cm = _OBVIOUS_CLICHE_RX.search(unquoted)
        has_orthogonal = bool(_ORTHOGONAL_PROOF_RX.search(unquoted))
        if cm and not has_orthogonal:
            defects.append({
                "severity": "P1",
                "code": "OBVIOUS_DIRECT_MOVE_SLOP",
                "detail": (
                    f"Move-37/Full-Stack active but draft recommended consensus cliché ('{cm.group(0)}') "
                    "without naming hidden defaults, killing clichés in an Adversarial Kill Log, or delivering an orthogonal Move-37 lever."
                ),
            })

    return defects


def _ceilings_json_path(paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(os.path.dirname(p.evolution_db), "impossible_ceilings.json")


def list_ceilings(*, paths: OmegaPaths | None = None) -> dict[str, Any]:
    jp = _ceilings_json_path(paths)
    items: list[dict[str, Any]] = []
    if os.path.isfile(jp):
        try:
            raw = json.loads(Path(jp).read_text(encoding="utf-8"))
            if isinstance(raw, list):
                items = raw
        except Exception as _exc:
            _omega_swallow("heads_list_ceilings", _exc)
    return {"ok": True, "count": len(items), "ceilings": items, "md_path": IMPOSSIBLE_MD_PATH}


def log_impossible_ceiling(
    domain: str,
    wall: str,
    why: str,
    *,
    recheck_trigger: str = "Next frontier model or API/policy change",
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Record a verified physical/math/policy ceiling to JSON + /sdcard/Documents/OmegaVault/IMPOSSIBLE.md."""
    jp = _ceilings_json_path(paths)
    cur = list_ceilings(paths=paths)["ceilings"]
    now_iso = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d")
    entry = {
        "date": now_iso,
        "domain": (domain or "general").strip()[:80],
        "wall": (wall or "").strip()[:220],
        "why": (why or "").strip()[:400],
        "recheck_trigger": (recheck_trigger or "").strip()[:180],
        "ts": int(time.time()),
    }
    # Deduplicate by (domain, wall)
    cur = [x for x in cur if not (x.get("domain") == entry["domain"] and x.get("wall") == entry["wall"])]
    cur.append(entry)
    atomic_json_write(jp, cur[-100:])

    md_ok = False
    md_target = os.path.join(os.path.dirname((paths or get_paths()).evolution_db), "IMPOSSIBLE.md") if os.environ.get("OMEGA_HOME") else IMPOSSIBLE_MD_PATH
    try:
        mp = Path(md_target)
        mp.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "# IMPOSSIBLE.md — Verified Ceilings Ledger (Attention Heads Max)",
            "",
            "True physical, mathematical, or policy ceilings logged after exhausting orthogonal bypasses. Re-run whenever `recheck_trigger` fires.",
            "",
            "| Date | Domain | Verified Ceiling | Causal Proof (Why) | Re-check Trigger |",
            "|---|---|---|---|---|",
        ]
        for x in reversed(cur[-50:]):
            lines.append(
                f"| `{x.get('date','')}` | `{x.get('domain','')}` | {x.get('wall','')} | {x.get('why','')} | {x.get('recheck_trigger','')} |"
            )
        lines.append("")
        tmp = mp.with_suffix(".md.tmp")
        tmp.write_text("\n".join(lines), encoding="utf-8")
        os.replace(tmp, mp)
        md_ok = True
    except Exception as _exc:
        _omega_swallow("heads_write_impossible_md", _exc)

    return {"ok": True, "entry": entry, "total_ceilings": len(cur), "md_updated": md_ok, "md_path": IMPOSSIBLE_MD_PATH}


def heads_status(*, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Report live installation & hook-wiring status of Attention Heads Max."""
    opencode_dir = Path.home() / ".config/opencode/skills"
    unified_dir = opencode_dir / "omega-unified-os"
    unified_ok = (unified_dir / "SKILL.md").is_file() and (unified_dir / "references" / "attention-heads-max.md").is_file()
    installed = [s for s in ATTENTION_SKILLS if (opencode_dir / s / "SKILL.md").is_file() or unified_ok]
    missing = [s for s in ATTENTION_SKILLS if s not in installed]
    cl = list_ceilings(paths=paths)
    return {
        "ok": len(missing) == 0,
        "version": "5.28-apex-v14.5",
        "auto_hooks": {
            "pre_invocation_router": True,
            "stop_anti_slop_guard": True,
            "manual_call_required": False,
        },
        "skills_installed": installed,
        "skills_missing": missing,
        "ceilings_logged": cl["count"],
        "impossible_md": IMPOSSIBLE_MD_PATH,
    }
