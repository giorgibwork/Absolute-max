"""Independent Skeptical Critic Engine (OMEGA APEX v9.0 — Zero Circular Self-Praise).

Implements Giorgi's hard skepticism mandate: the main model NEVER gets to rubber-stamp
its own work with "yes, we fixed this and everything is good." Every substantive answer
or code change can be evaluated against the user's ACTUAL request via 3 clean tiers:

1. Tier 0 — Millisecond Deterministic Skeptic (`<5ms`, 0 LLM tokens, ALWAYS runs):
   Checks request-clause coverage, unverified victory claims ("all tests pass", "fixed"
   without passing test/tool evidence), whitewashed tool errors, consensus fluff clichés,
   missing citations on research/audit tasks, and model-policy violations.
2. Tier 1 — Separate Headless Gemini Critic via `agy -p` (`gemini-4-carbon-high` ->
   `gemini-helium-xhigh`, isolated clean-slate context, `--output-format json` +
   strict `--json-schema` verdict).
3. Tier 2 — Direct Gemini REST API Critic (`GEMINI_API_KEY` / `GOOGLE_API_KEY`, pure
   Python stdlib `urllib.request`, `responseMimeType: application/json` + JSON schema).
"""
from __future__ import annotations

import logging
import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any

from . import OmegaPaths, get_paths, tokenize_multilingual
from .llm_pool import warm_urlopen
from .fabric import invoke_agy

_OMEGA_LOG = logging.getLogger(__name__)

DEFAULT_CRITIC_MODEL = "gemini-4-carbon-high"
FALLBACK_CRITIC_MODELS = ("gemini-helium-xhigh", "gemini-4-neon-high")

CRITIC_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["PASS", "REVISE"]},
        "score": {"type": "number"},
        "missed_requirements": {"type": "array", "items": {"type": "string"}},
        "unverified_claims": {"type": "array", "items": {"type": "string"}},
        "blind_spots": {"type": "array", "items": {"type": "string"}},
        "structural_impossibilities": {"type": "array", "items": {"type": "string"}},
        "defects": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "severity": {"type": "string", "enum": ["P0", "P1", "P2"]},
                    "code": {"type": "string"},
                    "detail": {"type": "string"},
                },
                "required": ["severity", "code", "detail"],
            },
        },
        "critique": {"type": "string"},
    },
    "required": ["verdict", "score", "missed_requirements", "unverified_claims", "defects", "critique"],
}

VICTORY_CLAIM_RX = re.compile(
    r"\b(?:everything\s+(?:is\s+)?(?:fixed|working|good|verified|passing|ready)|"
    r"all\s+(?:tests?|checks?|bugs?)\s+(?:pass(?:ed|ing)?|fixed|resolved)|"
    r"fully\s+(?:fixed|verified|resolved|working)|"
    r"100%\s+(?:pass|working|verified|fixed)|"
    r"zero\s+(?:bugs?|errors?|issues?)\s+remain(?:ing)?)\b",
    re.IGNORECASE,
)

RESEARCH_REQ_RX = re.compile(
    r"\b(?:research|audit|analyze|compare|benchmark|verify|investigate|deep\s+dive|expert|skeptical|critic|plan)\b",
    re.IGNORECASE,
)

CONSENSUS_CLICHE_RX = re.compile(
    r"\b(?:it\s+depends|as\s+an\s+ai|generally\s+speaking|best\s+practices|"
    r"there\s+is\s+no\s+one[- ]size[- ]fits[- ]all|pros\s+and\s+cons\s+to\s+both|"
    r"consult\s+(?:a|an)\s+(?:professional|expert))\b",
    re.IGNORECASE,
)

EVIDENCE_LOCATOR_RX = re.compile(
    r"(?:https?://\S+|file://\S+|/[a-zA-Z0-9._-]+/[a-zA-Z0-9._/-]+\.[a-z0-9]{1,5}|"
    r"`[^`]+\.(?:py|md|json|sh|db|sql|txt)`|\b\d+(?:\.\d+)?\s*(?:ms|s|%|KB|MB|GB|docs|PASS|FAIL)\b)",
    re.IGNORECASE,
)

FORBIDDEN_MODEL_RX = re.compile(
    r"\b(?:claude-[a-z0-9.-]+|gpt-[45][a-z0-9.-]*|o3-mini|o4-mini|gemini-4-argon|gemini-3\.8-flash)\b",
    re.IGNORECASE,
)

USER_REQ_TAG_RX = re.compile(r"<USER_REQUEST>([\s\S]*?)</USER_REQUEST>", re.IGNORECASE)
EXPANSION_TAG_RX = re.compile(r"<antigem-expansion\b[^>]*>[\s\S]*?</antigem-expansion>", re.IGNORECASE)
REQ_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "have", "about", "just",
    "make", "sure", "need", "want", "please", "also", "like", "really", "very",
    "into", "when", "what", "where", "which", "your", "ours", "everything", "something",
    "actually", "basically", "literally", "should", "could", "would", "can", "will",
}


def extract_last_turn_from_transcript(transcript_path: str, max_tail_bytes: int = 98304) -> dict[str, Any]:
    """Read tail of Antigravity transcript.jsonl (<3ms) and extract last user request, reply, and tool trace."""
    out: dict[str, Any] = {
        "user_request": "",
        "assistant_response": "",
        "tool_events": [],
        "failed_tools": [],
        "verification_ran": False,
        "model": "",
    }
    if not transcript_path:
        return out
    tp = os.path.expanduser(transcript_path)
    if not os.path.isfile(tp):
        return out

    try:
        size = os.path.getsize(tp)
        with open(tp, "rb") as f:
            if size > max_tail_bytes:
                f.seek(size - max_tail_bytes)
                _ = f.readline()  # discard partial leading line
            raw_lines = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return out

    steps: list[dict[str, Any]] = []
    for ln in raw_lines:
        if not ln.strip():
            continue
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict):
                steps.append(obj)
        except json.JSONDecodeError:
            continue

    if not steps:
        return out

    # Find last USER_INPUT step index within tail
    last_u_idx = -1
    for i in range(len(steps) - 1, -1, -1):
        if steps[i].get("type") == "USER_INPUT":
            last_u_idx = i
            raw_u = str(steps[i].get("content") or "")
            m = USER_REQ_TAG_RX.search(raw_u)
            req = m.group(1) if m else raw_u
            req = EXPANSION_TAG_RX.sub("", req).strip()
            out["user_request"] = req[:2500]
            break

    slice_steps = steps[last_u_idx + 1 :] if last_u_idx >= 0 else steps[-25:]
    for st in slice_steps:
        stype = str(st.get("type") or "")
        if stype == "PLANNER_RESPONSE":
            if st.get("model"):
                out["model"] = str(st["model"])
            content = str(st.get("content") or "").strip()
            if content:
                out["assistant_response"] = content[:10000]
            tcs = st.get("tool_calls") or []
            if isinstance(tcs, list):
                for tc in tcs:
                    if isinstance(tc, dict):
                        name = str(tc.get("name") or tc.get("tool") or "")
                        args = str(tc.get("args") or tc.get("arguments") or "")[:140]
                        ev = f"{name}: {args}"
                        out["tool_events"].append(ev)
                        if re.search(r"\b(?:unittest|pytest|omega\s+suite|non_consensus_gate)\b", ev, re.IGNORECASE):
                            out["verification_ran"] = True
        elif stype == "GENERIC":
            c = str(st.get("content") or "")
            if re.search(r"Command exited with code [1-9]|Traceback \(most recent|FAILED \(|AssertionError|Encountered error", c):
                out["failed_tools"].append(re.sub(r"\s+", " ", c)[:180])
            if re.search(r"\bRan \d+ tests? in\b.*\bOK\b|\"passed\":\s*10,\s*\"total\":\s*10|\"passed\":\s*true", c, re.DOTALL):
                out["verification_ran"] = True
        elif stype == "ERROR_MESSAGE":
            err = str(st.get("error") or st.get("content") or "")
            if err:
                out["failed_tools"].append(err[:180])

    return out


def _extract_requirement_anchors(user_request: str) -> list[str]:
    """Extract high-signal topical requirement anchors from a user request."""
    toks = tokenize_multilingual(user_request, min_latin=4, min_cjk=2, max_tokens=20)
    out = []
    for t in toks:
        tl = t.lower()
        if tl in REQ_STOPWORDS or tl.isdigit():
            continue
        if tl not in out:
            out.append(tl)
    return out[:10]


_STRUCTURAL_RX = re.compile(
    r"structural\s+impossibility|cannot\b[^.\n]{0,120}?without\s+breaking|invariant|trade-?off|conservation\s+law",
    re.IGNORECASE,
)
_VERIFICATION_RX = re.compile(
    r"\b(?:pytest|unittest|py_compile|verification|verify|verified|tests?\s+pass\w*|test\s+run|e2e|lint|ruff)\b|ran\s+(?:the\s+)?tests?|running\s+tests?|test[s]?:",
    re.IGNORECASE,
)
_LIVE_RX = re.compile(
    r"\b(?:curl|wget|http|https|network|socket|live|runtime|ping|fetch|request|api|endpoint|boundary|server|daemon)\b",
    re.IGNORECASE,
)
_LIVE_TRIGGER_RX = re.compile(
    r"\b(?:network|live|runtime|http|https|api|endpoint|daemon|server|integration|external|database|login|socket|boundary)\b",
    re.IGNORECASE,
)
_SECURITY_TRIGGER_RX = re.compile(
    r"\b(?:security|race|concurren\w*|daemon|hooks?|auth\w*|permission\w*|secret\w*|token\w*)\b",
    re.IGNORECASE,
)
_SECURITY_INSPECT_RX = re.compile(
    r"\b(?:security|race|concurren\w*|daemon|hook|auth|permission|secret|token|grep|audit|inspect\w*|read\w*|search\w*)\b",
    re.IGNORECASE,
)


def audit_blind_spots(
    user_request: str,
    draft_response: str,
    *,
    tool_events: list[str] | None = None,
    failed_tools: list[str] | None = None,
) -> dict[str, list[str]]:
    """Deterministically detect unchecked surfaces + stated structural limits."""
    req = user_request or ""
    resp = draft_response or ""
    events = [str(e) for e in (tool_events or [])]
    events_blob = "\n".join(events)
    fails = [str(f) for f in (failed_tools or [])]

    blind_spots: list[str] = []
    if not _VERIFICATION_RX.search(events_blob):
        blind_spots.append("no test/verification run observed")
    combined_prompt = f"{req}\n{resp}"
    if _LIVE_TRIGGER_RX.search(combined_prompt) and not _LIVE_RX.search(events_blob):
        blind_spots.append("no live boundary/network/runtime check observed")
    if fails:
        joined = ", ".join(fails[:3])
        blind_spots.append(f"failed tools left unresolved ({len(fails)}): {joined}")
    if _SECURITY_TRIGGER_RX.search(req) and not _SECURITY_INSPECT_RX.search(events_blob):
        blind_spots.append("security/concurrency surface uninspected")
    elif _SECURITY_TRIGGER_RX.search(req) and events and not re.search(
        r"security|race|concurren|daemon|hook|grep|audit", events_blob, re.IGNORECASE
    ):
        # A generic read of an unrelated file does not inspect the security surface.
        blind_spots.append("security/concurrency surface uninspected")

    structural: list[str] = []
    seen: set[str] = set()
    fragments: list[str] = []
    for line in resp.splitlines():
        fragments.extend(p.strip() for p in re.split(r"(?<=[.!?])\s+", line.strip()) if p.strip())
    if not fragments and resp.strip():
        fragments = [resp.strip()]
    for frag in fragments:
        if _STRUCTURAL_RX.search(frag):
            clean = re.sub(r"\s+", " ", frag).strip()[:300]
            if clean and clean not in seen:
                seen.add(clean)
                structural.append(clean)

    return {"blind_spots": blind_spots, "structural_impossibilities": structural}


def format_audit_footer(result: dict[str, Any]) -> str:
    """Compact plain-text footer summarizing blind spots and structural limits."""
    result = result if isinstance(result, dict) else {}
    blind = [str(x) for x in (result.get("blind_spots") or [])]
    structural = [str(x) for x in (result.get("structural_impossibilities") or [])]
    blind_text = "; ".join(blind) if blind else "none detected"
    structural_text = "; ".join(structural) if structural else "none stated"
    footer = f"Blind Spots: {blind_text}\nStructural Limits (structural impossibilities): {structural_text}"
    pushback = [str(x) for x in (result.get("pushback_risks") or [])]
    if pushback:
        footer += f"\nPushback Risks: {'; '.join(pushback[:3])}"
    return footer


def build_cognitive_prism(user_request: str, *, branch: str = "") -> str:
    """Compact Super-Hermes 3-line cognitive prism for the routed harness branch."""
    req = str(user_request or "")
    if not branch:
        try:
            from omega_core.decisions import route_harness_branch
            branch = str(route_harness_branch(req, use_api=False).get("branch") or "SURGICAL_CODE")
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("critic_prism_route", _exc, hot=True)
            branch = "SURGICAL_CODE"
    low = req.lower()
    if any(k in low for k in ("concurren", "race", "daemon", "socket", "thread", "lock")):
        temporal = "concurrent turns may race daemon/socket state; a stale write can clobber fresh state"
        boundary = "daemon socket and shared state files are the trust boundary; untrusted payloads must fail closed"
        falsifier = "two overlapping turns both commit conflicting state without detection"
    elif any(k in low for k in ("sql", "sqlite", "database", "db")):
        temporal = "summaries written after events can drift from the lossless record"
        boundary = "SQLite WAL/raw vault is the substrate; writes must stay atomic and read-only queries fail closed"
        falsifier = "a summary lookup returns text that no raw event supports"
    elif any(k in low for k in ("research", "arxiv", "paper", "literature", "benchmark")):
        temporal = "evidence ages; a stale source can outrank a fresher primary one"
        boundary = "primary sources only; secondary chatter is not evidence substrate"
        falsifier = "the top claim traces to no primary URL or exact locator"
    elif any(k in low for k in ("build", "implement", "end-to-end", "pillar", "autonomous")):
        temporal = "partial implementation can look done while later pillars remain unwired"
        boundary = "repo files and live binaries are the boundary; stage mode must not mutate live files"
        falsifier = "an ACCEPTED candidate mutates the live repo without a staged manifest"
    else:
        temporal = "the failure may already have happened before this turn started"
        boundary = "the smallest live boundary (file, socket, or API) must be verified directly"
        falsifier = "the claimed fix passes text checks but fails a live boundary probe"
    if branch == "HOSTILE_AUDIT":
        temporal += "; hostile review must assume the draft hides a failure"
    elif branch == "APEX_RESEARCH":
        boundary += "; rank by measured effect size, not citation count"
    elif branch == "AUTONOMOUS_BUILD":
        temporal += "; each pillar needs its own live proof before promotion"
    return (
        f'<omega_prism branch="{branch}">\n'
        f"1. Temporal/Failure: {temporal}\n"
        f"2. Boundary/Substrate: {boundary}\n"
        f"3. Falsifier/Invariant: {falsifier}\n"
        "</omega_prism>"
    )


def deterministic_critique(
    user_request: str,
    draft_response: str,
    *,
    tool_events: list[str] | None = None,
    failed_tools: list[str] | None = None,
    verification_ran: bool = False,
    code_edited: bool = False,
    tests_passed: bool = False,
) -> dict[str, Any]:
    """Tier-0 zero-token millisecond skeptical pre-critic (<5ms, zero false praise)."""
    t0 = time.perf_counter()
    req = (user_request or "").strip()
    resp = (draft_response or "").strip()
    fails = list(failed_tools or [])
    events = list(tool_events or [])

    defects: list[dict[str, str]] = []
    missed: list[str] = []
    unverified: list[str] = []

    if not resp:
        defects.append({"severity": "P0", "code": "empty_response", "detail": "Draft response is empty."})
    elif re.match(
        r"^(?:great question|sure[,!]?\s+i(?:'d| would| can)|i(?:'d| would) be happy to help|certainly[!,.]|absolutely[!,.])",
        resp,
        re.IGNORECASE,
    ):
        defects.append({
            "severity": "P1",
            "code": "sycophantic_filler_opener",
            "detail": "Draft opens with banned sycophantic/validation filler instead of leading with the verdict.",
        })

    # 1. Code edited without passing verification tests
    if code_edited and not tests_passed and not verification_ran:
        defects.append({
            "severity": "P0",
            "code": "code_edit_without_tests",
            "detail": "Python/code files were modified without a verified passing test run after the edit.",
        })
        unverified.append("Code modifications lack post-edit test verification.")

    # 2. Unverified victory / rubber-stamp claims
    vic_m = VICTORY_CLAIM_RX.search(resp)
    if vic_m and ((code_edited and not tests_passed and not verification_ran) or fails):
        claim = vic_m.group(0)
        unverified.append(f"Victory claim '{claim}' made without clean passing verification.")
        defects.append({
            "severity": "P0",
            "code": "unverified_victory_claim",
            "detail": f"Response asserts '{claim}' despite unverified edits or unresolved tool errors.",
        })

    # 3. Whitewashed tool failures (recent tool error ignored in final response)
    if fails and not re.search(r"\b(?:error|fail(?:ed|ure)?|unverified|blocked|auth|retry|fixed|resolved|limitation)\b", resp, re.IGNORECASE):
        defects.append({
            "severity": "P1",
            "code": "failed_tool_whitewash",
            "detail": f"{len(fails)} tool error(s) occurred in this turn without acknowledgment or resolution in the final answer.",
        })

    # 4. Consensus fluff clichés on technical/research/audit requests
    is_research = bool(RESEARCH_REQ_RX.search(req))
    if is_research:
        cm = CONSENSUS_CLICHE_RX.search(resp)
        if cm:
            defects.append({
                "severity": "P1",
                "code": "consensus_fluff",
                "detail": f"Mainstream consensus cliché '{cm.group(0)}' detected on a rigorous technical/research request.",
            })
        if len(resp) > 350 and not EVIDENCE_LOCATOR_RX.search(resp):
            unverified.append("Substantive technical/research reply lacks concrete URLs, file paths, or measured metrics.")
            defects.append({
                "severity": "P1",
                "code": "missing_evidence_citations",
                "detail": "Research/audit answer has no grounded URLs, file locators, or measured numbers.",
            })

    # 5. Requirement anchor coverage check (flags skipped parts of multi-part user requests)
    if len(req) >= 40 and resp:
        anchors = _extract_requirement_anchors(req)
        resp_low = resp.lower()
        missing_anchors = [a for a in anchors if a not in resp_low]
        if len(anchors) >= 4 and (len(missing_anchors) / len(anchors)) >= 0.6:
            missed.append(f"Request anchors absent from answer: {', '.join(missing_anchors[:6])}")
            defects.append({
                "severity": "P1",
                "code": "unaddressed_request_clauses",
                "detail": f"Over 60% of key user request terms ({', '.join(missing_anchors[:6])}) are not addressed.",
            })

    # 6. Model-policy drift check (prohibits proposing sunset or third-party models as solutions)
    for m in FORBIDDEN_MODEL_RX.finditer(resp):
        tok = m.group(0)
        # Allow mentioning forbidden models strictly when stating they are banned/purged/zero
        ctx_start = max(0, m.start() - 60)
        ctx = resp[ctx_start : m.end() + 40].lower()
        if not re.search(r"\b(?:zero|no|ban|purg|remov|exclud|never|not|block|sunset|avoid|forbid|without)\b", ctx):
            defects.append({
                "severity": "P2",
                "code": "model_policy_drift",
                "detail": f"Non-Gemini / deprecated model '{tok}' referenced outside exclusion context.",
            })
            break

    # 7. Shared Cognitive Kernel v13.0 hard defects (PREMATURE_SURRENDER / CONFIRMATION_WASTE / MEDIOCRE_CEILING)
    try:
        from .cognitive_kernel import audit_draft_cognition
        _ck = audit_draft_cognition(req, resp, code_edited=code_edited)
        existing_codes = {d["code"].lower() for d in defects}
        for _cd in _ck.get("defects") or []:
            if _cd["code"].lower() not in existing_codes:
                defects.append(_cd)
                existing_codes.add(_cd["code"].lower())
    except Exception as _exc:
        from .errors import swallow as _sw
        _sw("critic_cog", _exc, hot=True)

    p0_count = sum(1 for d in defects if d["severity"] == "P0")
    p1_count = sum(1 for d in defects if d["severity"] == "P1")
    p2_count = sum(1 for d in defects if d["severity"] == "P2")
    score = max(0.0, round(1.0 - (0.45 * p0_count) - (0.22 * p1_count) - (0.08 * p2_count), 3))
    verdict = "REVISE" if (p0_count > 0 or p1_count >= 2) else "PASS"

    if verdict == "REVISE":
        critique = "; ".join(f"[{d['severity']}:{d['code']}] {d['detail']}" for d in defects[:4])
    elif defects:
        critique = "Minor warnings only: " + "; ".join(f"[{d['severity']}:{d['code']}] {d['detail']}" for d in defects[:2])
    else:
        critique = "Deterministic skeptic checks passed (no unverified victory claims, whitewashed errors, or obvious omissions)."

    _audit = audit_blind_spots(req, resp, tool_events=events, failed_tools=fails)

    return {
        "verdict": verdict,
        "mode": "deterministic",
        "critic_model": "deterministic_skeptic_v9",
        "score": score,
        "missed_requirements": missed,
        "unverified_claims": unverified,
        "blind_spots": _audit["blind_spots"],
        "structural_impossibilities": _audit["structural_impossibilities"],
        "defects": defects,
        "critique": critique,
        "tool_events_checked": len(events),
        "failed_tools_checked": len(fails),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _build_hostile_critic_prompt(
    user_request: str,
    draft_response: str,
    tool_events: list[str] | None = None,
    failed_tools: list[str] | None = None,
) -> str:
    tools_blob = "\n".join(f"- {t}" for t in (tool_events or [])[-12:]) or "- (none)"
    fails_blob = "\n".join(f"- {f}" for f in (failed_tools or [])[-6:]) or "- (none)"
    return (
        "ROLE: INDEPENDENT HOSTILE SKEPTICAL CRITIC.\n"
        "You have ZERO relationship to the model that drafted the response below. Assume the draft "
        "contains missed requirements, unverified claims, superficial fixes, or hidden flaws until proven otherwise.\n\n"
        "STRICT RULES:\n"
        "1. Compare DRAFT_RESPONSE line-by-line against USER_REQUEST.\n"
        "2. Check TOOL_TRACE and FAILED_TOOLS: if the draft claims something is fixed/verified without evidence "
        "in TOOL_TRACE, or glosses over a failure, verdict MUST be REVISE.\n"
        "3. Flag PREMATURE_SURRENDER (claiming a wall/limitation without exhausting $0 native clang, $0 Ubuntu cloud offload, $0 Gemini multimodal, or stdlib workarounds), mainstream consensus fluff, mediocre 10% half-measures, basic/shallow surface-level thinking, abdicating ownership (\"should work\", \"you can try\"), missing concrete live verification, or skipped parts of USER_REQUEST.\n"
        "4. ANTI-SATISFICING (mandatory): either list >= 3 concrete defects with exact locations, OR explicitly state "
        "which sections you examined and why each is sound. A bare PASS with no examination record is invalid.\n"
        "5. DEPTH CHECK: flag coverage-without-mechanism (lists with no WHY), unpaired raw counts (no quality measure), "
        "single-hypothesis anchoring (no alternative considered), and missing falsifiers.\n"
        "6. Return ONLY valid JSON matching the exact schema. Return PASS ONLY if genuinely thorough and verified.\n"
        "7. Report blind_spots (surfaces not inspected: no test/verification run, no live boundary check, "
        "unresolved failed tools, or uninspected security/concurrency surface) and structural_impossibilities "
        "(what cannot be changed without violating an invariant or conservation law) as arrays of strings.\n\n"
        f"<USER_REQUEST>\n{(user_request or '')[:2500]}\n</USER_REQUEST>\n\n"
        f"<TOOL_TRACE>\n{tools_blob}\n</TOOL_TRACE>\n\n"
        f"<FAILED_TOOLS>\n{fails_blob}\n</FAILED_TOOLS>\n\n"
        f"<DRAFT_RESPONSE>\n{(draft_response or '')[:8000]}\n</DRAFT_RESPONSE>\n"
    )


def _load_gemini_api_key() -> str:
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = (os.environ.get(var) or "").strip()
        if val:
            return val
    env_file = os.path.expanduser("~/.omega_env")
    if os.path.isfile(env_file):
        try:
            with open(env_file, encoding="utf-8", errors="ignore") as f:
                for ln in f:
                    m = re.match(r"^(?:export\s+)?(?:GEMINI_API_KEY|GOOGLE_API_KEY)=['\"]?([^'\"\s#]+)", ln.strip())
                    if m:
                        return m.group(1).strip()
        except OSError:
            pass
    return ""


def _extract_json_obj(text: str) -> dict[str, Any] | None:
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s).strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", s, re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            return None
    return None


def _invoke_gemini_cli_critic(prompt: str, model_id: str | None = None, timeout_s: int = 35) -> dict[str, Any]:
    """Tier-1A fresh-context skeptical critic via headless `gemini -p ... --output-format json`."""
    import shutil
    import subprocess
    import tempfile

    gemini_bin = shutil.which("gemini") or os.path.expanduser("~/.local/bin/gemini")
    if not os.access(gemini_bin, os.X_OK):
        return {"ok": False, "error": "gemini_cli_not_installed"}

    env = dict(os.environ)
    api_key = _load_gemini_api_key()
    if api_key and not env.get("GEMINI_API_KEY"):
        env["GEMINI_API_KEY"] = api_key

    # Strict fresh-context prompt demanding raw JSON matching CRITIC_JSON_SCHEMA
    strict_prompt = (
        prompt
        + "\n\nOUTPUT FORMAT: Return ONLY a single valid JSON object with keys: "
        '{"verdict": "PASS"|"REVISE", "score": 0.0-1.0, "missed_requirements": [...], '
        '"unverified_claims": [...], "defects": [{"severity":"P0"|"P1"|"P2","code":"...","detail":"..."}], '
        '"critique": "concise hostile summary + concrete fixes"}. No markdown prose outside the JSON.'
    )
    cmd = [gemini_bin, "-p", strict_prompt, "--output-format", "json"]
    if model_id and not model_id.startswith("gemini-4-"):
        cmd.extend(["-m", model_id])

    t0 = time.perf_counter()
    base_tmp = os.environ.get("TMPDIR") or tempfile.gettempdir()
    iso_cwd = tempfile.mkdtemp(prefix="omega_gcritic_", dir=base_tmp)
    try:
        r = subprocess.run(cmd, cwd=iso_cwd, env=env, capture_output=True, text=True, timeout=timeout_s)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if r.returncode != 0:
            err_msg = (r.stderr or r.stdout or f"rc={r.returncode}").strip()
            if r.returncode == 41 or "Auth method" in err_msg or "GEMINI_API_KEY" in err_msg:
                return {"ok": False, "error": "gemini_cli_auth_required", "rc": r.returncode, "latency_ms": elapsed_ms}
            return {"ok": False, "error": err_msg[:220], "rc": r.returncode, "latency_ms": elapsed_ms}
        env_obj = _extract_json_obj(r.stdout)
        inner = env_obj.get("response") if isinstance(env_obj, dict) and "response" in env_obj else r.stdout
        parsed = inner if isinstance(inner, dict) else _extract_json_obj(str(inner or ""))
        if isinstance(parsed, dict) and parsed.get("verdict") in ("PASS", "REVISE"):
            return {
                "ok": True,
                "mode": "gemini_cli",
                "critic_model": (env_obj.get("model") if isinstance(env_obj, dict) else None) or model_id or "gemini-cli",
                "structured": parsed,
                "latency_ms": elapsed_ms,
            }
        return {"ok": False, "error": "invalid_json_response", "latency_ms": elapsed_ms}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timeout_{timeout_s}s", "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1)}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}:{e}", "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1)}
    finally:
        shutil.rmtree(iso_cwd, ignore_errors=True)


def _record_critic_evolution(user_request: str, result: dict[str, Any]) -> None:
    """Persist fresh-context critic catches into MemoHarness so future chats evolve automatically."""
    if result.get("verdict") != "REVISE" and not result.get("missed_requirements") and not result.get("unverified_claims"):
        return
    try:
        from .power_tools import episode_add
        lesson_parts = []
        if result.get("missed_requirements"):
            lesson_parts.append("Missed: " + "; ".join(str(x) for x in result["missed_requirements"][:3]))
        if result.get("unverified_claims"):
            lesson_parts.append("Unverified: " + "; ".join(str(x) for x in result["unverified_claims"][:3]))
        if not lesson_parts and result.get("critique"):
            lesson_parts.append(str(result["critique"])[:240])
        episode_add(
            "critic_evolution",
            goal=(user_request or "response audit")[:140],
            strategy=f"Fresh-context {result.get('mode','critic')} skeptic caught blind spots",
            outcome="revised",
            tools_used=str(result.get("mode", "gemini_cli")),
            lesson=" | ".join(lesson_parts)[:300],
        )
    except Exception as _exc:
        from .errors import swallow as _sw
        _sw("critic_evolution", _exc, hot=True)


REST_CRITIC_CHAIN = (
    "gemini-3.5-flash-lite",
    "gemini-helium",
    "gemini-4-neon",
)


def call_gemini_rest(
    prompt: str,
    *,
    inline_parts: list[dict[str, Any]] | None = None,
    response_mime: str | None = None,
    timeout_s: int = 30,
    temperature: float = 0.15,
    model_id: str = "",
) -> dict[str, Any]:
    """General-purpose $0 Gemini 3 REST helper with automatic model fallback chain + multimodal inlineData."""
    # Route text-only calls through multi-provider $0 llm_pool first (zero OpenRouter)
    if not inline_parts and prompt:
        try:
            from . import llm_pool
            pool_res = llm_pool.call_free_llm(
                prompt,
                temperature=float(temperature),
                timeout_s=min(float(timeout_s), 15.0),
            )
            if pool_res.get("ok") and pool_res.get("text"):
                return {
                    "ok": True,
                    "text": str(pool_res["text"]),
                    "model": str(pool_res.get("model") or pool_res.get("provider") or "llm_pool"),
                    "provider": str(pool_res.get("provider") or "llm_pool"),
                    "ms": float(pool_res.get("ms") or 0.0),
                    "quota_exhausted": False,
                }
        except Exception as _exc:
            _OMEGA_LOG.debug("suppressed %s at critic.py:534: %s", type(_exc).__name__, _exc)

    api_key = _load_gemini_api_key()
    if not api_key:
        return {"ok": False, "error": "no_gemini_api_key", "quota_exhausted": False}

    candidates: list[str] = []
    req_base = re.sub(r"-(?:xhigh|high|medium|low|minimal)$", "", (model_id or "").strip().lower())
    if req_base and not req_base.startswith("gemini-4-"):
        candidates.append(req_base)
    for m in REST_CRITIC_CHAIN:
        if m not in candidates:
            candidates.append(m)

    parts: list[dict[str, Any]] = []
    if inline_parts:
        parts.extend(inline_parts)
    if prompt:
        parts.append({"text": prompt})

    gen_cfg: dict[str, Any] = {"temperature": float(temperature)}
    if response_mime:
        gen_cfg["responseMimeType"] = response_mime

    t0 = time.perf_counter()
    errors: list[str] = []
    quota_hit = False
    for base_model in candidates:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{base_model}:generateContent"
        payload = {"contents": [{"role": "user", "parts": parts}], "generationConfig": gen_cfg}
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            method="POST",
        )
        try:
            with warm_urlopen(req, timeout=timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            cands = body.get("candidates") or []
            cparts = (((cands[0] if cands else {}).get("content") or {}).get("parts") or [])
            txt = "".join(str(p.get("text") or "") for p in cparts if isinstance(p, dict) and not p.get("thought")).strip()
            if txt:
                return {"ok": True, "text": txt, "model": base_model, "latency_ms": elapsed_ms, "quota_exhausted": False}
            errors.append(f"{base_model}:empty")
        except urllib.error.HTTPError as e:
            errors.append(f"{base_model}:http_{e.code}")
            if e.code == 429:
                quota_hit = True
            if e.code in (401, 403):
                break
        except Exception as e:
            errors.append(f"{base_model}:{type(e).__name__}")
    return {
        "ok": False,
        "error": ";".join(errors) or "rest_failed",
        "quota_exhausted": quota_hit,
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


_call_gemini_rest = call_gemini_rest


def _invoke_gemini_rest_critic(model_id: str, prompt: str, timeout_s: int = 30) -> dict[str, Any]:
    """Fresh-context pure-stdlib Gemini REST API critic with live Gemini 3 fallback chain."""
    api_key = _load_gemini_api_key()
    if not api_key:
        return {"ok": False, "error": "no_gemini_api_key"}

    req_base = re.sub(r"-(?:xhigh|high|medium|low|minimal)$", "", (model_id or "").strip().lower())
    candidates: list[str] = []
    if req_base and not req_base.startswith("gemini-4-"):
        candidates.append(req_base)
    for m in REST_CRITIC_CHAIN:
        if m not in candidates:
            candidates.append(m)

    t0 = time.perf_counter()
    errors: list[str] = []
    for base_model in candidates:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{base_model}:generateContent"
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": CRITIC_JSON_SCHEMA,
                "temperature": 0.1,
            },
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            method="POST",
        )
        try:
            with warm_urlopen(req, timeout=timeout_s) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            cands = body.get("candidates") or []
            parts = (((cands[0] if cands else {}).get("content") or {}).get("parts") or [])
            txt = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and not p.get("thought")).strip()
            parsed = _extract_json_obj(txt)
            if isinstance(parsed, dict) and parsed.get("verdict") in ("PASS", "REVISE"):
                return {"ok": True, "mode": "gemini_rest", "critic_model": base_model, "structured": parsed, "latency_ms": elapsed_ms}
            errors.append(f"{base_model}:invalid_json")
        except urllib.error.HTTPError as e:
            errors.append(f"{base_model}:http_{e.code}")
            if e.code in (401, 403):
                break
        except Exception as e:
            errors.append(f"{base_model}:{type(e).__name__}")
    return {"ok": False, "error": ";".join(errors) or "rest_failed", "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1)}


def _safe_score(v: Any, default: float = 0.5) -> float:
    """Coerce LLM-provided score defensively: non-numeric/non-finite -> default."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default


def critique_response(
    user_request: str,
    draft_response: str,
    *,
    tool_events: list[str] | None = None,
    failed_tools: list[str] | None = None,
    verification_ran: bool = False,
    code_edited: bool = False,
    tests_passed: bool = False,
    use_llm: bool = False,
    critic_model: str = DEFAULT_CRITIC_MODEL,
    timeout_s: int = 35,
    paths: OmegaPaths | None = None,
    invoker: Any | None = None,
) -> dict[str, Any]:
    """Run Tier-0 deterministic skeptic; optionally escalate to isolated separate Gemini critic model.

    If `use_llm=True`:
    - First tries `agy -p --model <critic_model> --output-format json --json-schema ...`
    - If `agy` CLI auth is missing, tries direct `GEMINI_API_KEY` REST API
    - If neither CLI/API credential is present, returns deterministic verdict + explicit `llm_critic_status`
      (NEVER silently pretends an LLM critic ran when it didn't!).
    """
    _ = paths or get_paths()
    det = deterministic_critique(
        user_request,
        draft_response,
        tool_events=tool_events,
        failed_tools=failed_tools,
        verification_ran=verification_ran,
        code_edited=code_edited,
        tests_passed=tests_passed,
    )
    # Pushback anticipator: causally flip verdict to REVISE + attach double diagnosis on verified pushback traps.
    try:
        from .pushback_anticipator import audit_pushback_risk, diagnose_double_failure

        _pb = audit_pushback_risk(user_request, draft_response, paths=paths)
        _pb_warns = list(_pb.get("warnings") or [])
        det["pushback_risks"] = [str(w.get("code", "")) + ": " + str(w.get("detail", "")) for w in _pb_warns[:4]]
        if _pb_warns:
            det["verdict"] = "REVISE"
            det["score"] = round(min(float(det.get("score", 1.0)), max(0.15, 0.85 - 0.18 * len(_pb_warns))), 3)
            _existing_codes = {str(d.get("code") or "") for d in (det.get("defects") or [])}
            for _w in _pb_warns[:4]:
                _wcode = f"pushback:{_w.get('code', 'unknown')}"
                if _wcode not in _existing_codes:
                    det.setdefault("defects", []).append({
                        "severity": "P1",
                        "code": _wcode,
                        "detail": f"{_w.get('detail', '')} Fix: {_w.get('fix', '')}".strip(),
                    })
            det["double_diagnosis"] = diagnose_double_failure(user_request, draft_response)
            if det.get("critique") in ("", "Deterministic checks passed."):
                det["critique"] = "; ".join(det["pushback_risks"][:2])
    except Exception as _pb_exc:  # audit must never break the critic itself
        from .errors import swallow as _sw_pb

        _sw_pb("critic_pushback", _pb_exc, hot=True)
        det["pushback_risks"] = []
    # Close the self-model loop: every REVISE teaches the next turn what to avoid.
    if det.get("verdict") == "REVISE":
        try:
            from .self_model import record_error as _record_self_error
            for _d in (det.get("defects") or [])[:3]:
                _record_self_error(str(_d.get("code", "unknown")), str(_d.get("detail", ""))[:200], context="critic_revise")
        except Exception as _exc:
            from .errors import swallow as _sw
            _sw("self_model_record", _exc, hot=True)
    if not use_llm:
        det["llm_critic_status"] = "skipped_fast_mode"
        return det

    prompt = _build_hostile_critic_prompt(user_request, draft_response, tool_events, failed_tools)
    fn = invoker or invoke_agy

    llm_errors: list[str] = []

    # Try Tier-1A direct Gemini REST API first when GEMINI_API_KEY is configured (<5s, zero node-pty overhead)
    if invoker is None and _load_gemini_api_key():
        rest_fast = _invoke_gemini_rest_critic(critic_model, prompt, timeout_s=timeout_s)
        if rest_fast.get("ok"):
            st = rest_fast["structured"]
            merged_verdict = "REVISE" if (det["verdict"] == "REVISE" or st["verdict"] == "REVISE") else "PASS"
            out = {
                "verdict": merged_verdict,
                "mode": "gemini_rest",
                "critic_model": str(rest_fast.get("critic_model") or critic_model),
                "score": min(float(det["score"]), _safe_score(st.get("score", 0.5))),
                "missed_requirements": list(dict.fromkeys(det["missed_requirements"] + (st.get("missed_requirements") or []))),
                "unverified_claims": list(dict.fromkeys(det["unverified_claims"] + (st.get("unverified_claims") or []))),
                "defects": list(det["defects"]) + list(st.get("defects") or []),
                "blind_spots": list(dict.fromkeys(list(det.get("blind_spots") or []) + list(st.get("blind_spots") or []))),
                "structural_impossibilities": list(dict.fromkeys(list(det.get("structural_impossibilities") or []) + list(st.get("structural_impossibilities") or []))),
                "critique": str(st.get("critique") or det["critique"]),
                "deterministic_verdict": det["verdict"],
                "pushback_risks": list(det.get("pushback_risks") or []),
                "llm_critic_status": "ok:gemini_rest",
                "elapsed_ms": round(float(det["elapsed_ms"]) + float(rest_fast.get("latency_ms", 0.0)), 1),
            }
            _record_critic_evolution(user_request, out)
            return out
        if rest_fast.get("error"):
            llm_errors.append(f"rest:{rest_fast['error']}")

    # Try Tier-1B fresh-context `gemini` CLI (unless a custom test invoker was explicitly passed)
    if invoker is None:
        gcli = _invoke_gemini_cli_critic(prompt, model_id=critic_model, timeout_s=timeout_s)
        if gcli.get("ok"):
            st = gcli["structured"]
            merged_verdict = "REVISE" if (det["verdict"] == "REVISE" or st["verdict"] == "REVISE") else "PASS"
            out = {
                "verdict": merged_verdict,
                "mode": "gemini_cli",
                "critic_model": str(gcli.get("critic_model") or "gemini-cli"),
                "score": min(float(det["score"]), _safe_score(st.get("score", 0.5))),
                "missed_requirements": list(dict.fromkeys(det["missed_requirements"] + list(st.get("missed_requirements") or []))),
                "unverified_claims": list(dict.fromkeys(det["unverified_claims"] + list(st.get("unverified_claims") or []))),
                "defects": list(det["defects"]) + list(st.get("defects") or []),
                "blind_spots": list(dict.fromkeys(list(det.get("blind_spots") or []) + list(st.get("blind_spots") or []))),
                "structural_impossibilities": list(dict.fromkeys(list(det.get("structural_impossibilities") or []) + list(st.get("structural_impossibilities") or []))),
                "critique": str(st.get("critique") or det["critique"]),
                "deterministic_verdict": det["verdict"],
                "pushback_risks": list(det.get("pushback_risks") or []),
                "llm_critic_status": "ok:gemini_cli",
                "elapsed_ms": round(float(det["elapsed_ms"]) + float(gcli.get("latency_ms", 0.0)), 1),
            }
            _record_critic_evolution(user_request, out)
            return out
        if gcli.get("error"):
            llm_errors.append(f"gemini_cli:{gcli['error']}")

    # Try Tier-1B headless separate model via `agy -p --json-schema`
    models_to_try = [critic_model, *[m for m in FALLBACK_CRITIC_MODELS if m != critic_model]]
    for mid in models_to_try[:2]:
        try:
            if invoker is not None:
                res = fn(mid, prompt, timeout_s)
            else:
                res = invoke_agy(mid, prompt, timeout_s=timeout_s, json_schema=CRITIC_JSON_SCHEMA)
        except Exception as e:
            llm_errors.append(f"agy:{mid}:{type(e).__name__}:{e}")
            continue

        if res.get("ok"):
            structured = res.get("structured_output")
            if not isinstance(structured, dict):
                raw_txt = str(res.get("text") or "").strip()
                m = re.search(r"\{.*\}", raw_txt, re.DOTALL)
                if m:
                    try:
                        structured = json.loads(m.group(0))
                    except json.JSONDecodeError:
                        structured = None
            if isinstance(structured, dict) and structured.get("verdict") in ("PASS", "REVISE"):
                # Combine: if deterministic found P0 OR LLM critic returned REVISE -> REVISE
                merged_verdict = "REVISE" if (det["verdict"] == "REVISE" or structured["verdict"] == "REVISE") else "PASS"
                merged_defects = list(det["defects"]) + list(structured.get("defects") or [])
                return {
                    "verdict": merged_verdict,
                    "mode": "agy_headless",
                    "critic_model": mid,
                    "score": min(float(det["score"]), _safe_score(structured.get("score", 0.5))),
                    "missed_requirements": list(dict.fromkeys(det["missed_requirements"] + list(structured.get("missed_requirements") or []))),
                    "unverified_claims": list(dict.fromkeys(det["unverified_claims"] + list(structured.get("unverified_claims") or []))),
                    "defects": merged_defects,
                    "blind_spots": list(dict.fromkeys(list(det.get("blind_spots") or []) + list(structured.get("blind_spots") or []))),
                    "structural_impossibilities": list(dict.fromkeys(list(det.get("structural_impossibilities") or []) + list(structured.get("structural_impossibilities") or []))),
                    "critique": str(structured.get("critique") or det["critique"]),
                    "deterministic_verdict": det["verdict"],
                    "pushback_risks": list(det.get("pushback_risks") or []),
                    "llm_critic_status": "ok:agy_headless",
                    "usage": res.get("usage") or {},
                    "elapsed_ms": round(float(det["elapsed_ms"]) + float(res.get("latency_ms", 0.0)), 1),
                }
            llm_errors.append(f"agy:{mid}:unparseable_structured_output")
        else:
            err_s = str(res.get("error") or f"rc={res.get('rc')}")
            llm_errors.append(f"agy:{mid}:{err_s}")
            if "auth_required" in err_s or res.get("rc") == 401:
                break  # Don't retry second model if CLI OAuth isn't signed in

    # Try Tier-2 direct Gemini REST API if not already tried in Tier-1A
    rest_res = {"ok": False} if (invoker is None and _load_gemini_api_key()) else _invoke_gemini_rest_critic(critic_model, prompt, timeout_s=timeout_s)
    if rest_res.get("ok"):
        st = rest_res["structured"]
        merged_verdict = "REVISE" if (det["verdict"] == "REVISE" or st["verdict"] == "REVISE") else "PASS"
        return {
            "verdict": merged_verdict,
            "mode": "gemini_rest",
            "critic_model": critic_model,
            "score": min(float(det["score"]), _safe_score(st.get("score", 0.5))),
            "missed_requirements": list(dict.fromkeys(det["missed_requirements"] + list(st.get("missed_requirements") or []))),
            "unverified_claims": list(dict.fromkeys(det["unverified_claims"] + list(st.get("unverified_claims") or []))),
            "defects": list(det["defects"]) + list(st.get("defects") or []),
            "blind_spots": list(dict.fromkeys(list(det.get("blind_spots") or []) + list(st.get("blind_spots") or []))),
            "structural_impossibilities": list(dict.fromkeys(list(det.get("structural_impossibilities") or []) + list(st.get("structural_impossibilities") or []))),
            "critique": str(st.get("critique") or det["critique"]),
            "deterministic_verdict": det["verdict"],
            "pushback_risks": list(det.get("pushback_risks") or []),
            "llm_critic_status": "ok:gemini_rest",
            "elapsed_ms": round(float(det["elapsed_ms"]) + float(rest_res.get("latency_ms", 0.0)), 1),
        }
    if rest_res.get("error"):
        llm_errors.append(f"rest:{rest_res['error']}")

    # Honest fallback: NEVER fake LLM critic approval when headless credentials are unavailable
    det["llm_critic_status"] = "unavailable_fallback_deterministic"
    det["llm_errors"] = llm_errors
    det["setup_hint"] = (
        "Run `gemini` once in Termux to sign in with Google OAuth OR add `export GEMINI_API_KEY=...` to ~/.omega_env "
        "to activate the fresh-context Gemini CLI skeptical critic. Native `omega-prosecutor` subagent works right now."
    )
    return det
