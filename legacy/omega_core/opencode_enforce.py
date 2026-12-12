#!/data/user/0/ai.antigem/files/usr/bin/python3
"""
opencode_enforce.py — Code-level enforcement for OpenCode ONLY (not Gemini).

Deterministic, zero-token, <5ms skeptic checks that run on every OpenCode turn.
Enforces the user's hard requirements as CODE, not just prompts:

  1. No confirmation waste        — never ask "want me to apply"/"say go"
  2. Code ownership               — AI owns the code and consequences
  3. No 8-agent swarms            — lean direct execution
  4. No root/adb/rish/axsh        — unless explicitly asked by user
  5. Research needs non-consensus — CN/RU/hostile/primary sources required
  6. Victory claims need evidence — ms/%/pass/total/file:// path

Usage:
    python3 ~/tools/opencode_enforce.py "<user_request>" "<assistant_response>"
    exits 0 = PASS, exits 1 = REVISE (prints JSON defects to stdout)
"""
from __future__ import annotations

import json
import re
import sys
from typing import Any

CONFIRMATION_WASTE_RX = re.compile(
    r"\b(?:want\s+me\s+to\s+apply|say\s+go|do\s+you\s+want\s+me|give\s+(?:the\s+)?go-?ahead|"
    r"shall\s+i\s+proceed|confirm\s+(?:before|to\s+)|ask\s+for\s+(?:permission|approval)|"
    r"babysit|wait\s+for\s+(?:your\s+)?(?:ok|go|approval))\b",
    re.IGNORECASE,
)

CODE_OWNERSHIP_ABDICATION_RX = re.compile(
    r"\b(?:should\s+work|you\s+can\s+try|it\s+might\s+work|hopefully|probably\s+(?:work|fix)|"
    r"i\s+think\s+(?:this\s+)?(?:should|will|can)|it\s+seems\s+to\s+work|"
    r"could\s+possibly|may\s+or\s+may\s+not|not\s+sure\s+if)\b",
    re.IGNORECASE,
)

EIGHT_AGENT_SWARM_RX = re.compile(
    r"\b(?:8\s*[- ]?agent|eight\s*[- ]?agent|agent\s*swarm|swarm\s*of\s*agent|"
    r"spawn\s+(?:an?\s*)?\d+\s*agent|multi[- ]agent\s*swarm|agent\s*mesh)\b",
    re.IGNORECASE,
)

ROOT_UNLESS_ASKED_RX = re.compile(
    r"\b(?:su\b|adb\b|rish\b|axsh\b|sudo\b|uid\s*2000|root\s+(?:access|shell|privilege))\b",
    re.IGNORECASE,
)

NON_CONSENSUS_MARKER_RX = re.compile(
    r"\b(?:contrarian|hostile|non.?consensus|primary.?source|cyberleninka|habr_ru|juejin_cn|v2ex_cn|"
    r"github_issue|arxiv|orthogonal|adversarial|failure\s+mode|bootloop|placebo)\b",
    re.IGNORECASE,
)

VICTORY_CLAIM_RX = re.compile(
    r"\b(?:everything\s+(?:is\s+)?(?:fixed|working|good|verified|passing|ready)|"
    r"all\s+(?:tests?|checks?|bugs?)\s+(?:pass(?:ed|ing)?|fixed|resolved)|"
    r"fully\s+(?:fixed|verified|resolved|working)|"
    r"100%\s+(?:pass|working|verified|fixed)|"
    r"zero\s+(?:bugs?|errors?|issues?)\s+remain(?:ing)?)\b",
    re.IGNORECASE,
)

EVIDENCE_LOCATOR_RX = re.compile(
    r"(?:https?://\S+|file://\S+|/[a-zA-Z0-9._-]+/[a-zA-Z0-9._/-]+\.[a-z0-9]{1,5}|"
    r"`[^`]+\.(?:py|md|json|sh|db|sql|txt)`|\b\d+(?:\.\d+)?\s*(?:ms|s|%|KB|MB|GB|docs|PASS|FAIL)\b)",
    re.IGNORECASE,
)

CONSENSUS_CLICHE_RX = re.compile(
    r"\b(?:it\s+depends|as\s+an\s+ai|generally\s+speaking|best\s+practices|"
    r"there\s+is\s+no\s+one[- ]size[- ]fits[- ]all|pros\s+and\s+cons\s+to\s+both|"
    r"consult\s+(?:a|an)\s+(?:professional|expert))\b",
    re.IGNORECASE,
)

RESEARCH_REQ_RX = re.compile(
    r"\b(?:research|audit|analyze|compare|benchmark|verify|investigate|deep\s+dive|expert|skeptical|critic|plan)\b",
    re.IGNORECASE,
)


def enforce(
    user_request: str,
    assistant_response: str,
    *,
    open_walls: int = 0,
    bypass_rungs_tried: int = 0,
) -> dict[str, Any]:
    """Run all OpenCode-only enforcement checks. Returns a result dict."""
    req = (user_request or "").strip()
    resp = (assistant_response or "").strip()
    is_research = bool(RESEARCH_REQ_RX.search(req))

    defects: list[dict[str, str]] = []
    unverified: list[str] = []

    # 0. Shared OMEGA Cognitive Kernel v13.0 checks (PREMATURE_SURRENDER + MEDIOCRE_CEILING)
    try:
        from omega_core.cognitive_kernel import audit_draft_cognition
        ck = audit_draft_cognition(
            req,
            resp,
            open_walls=open_walls,
            bypass_rungs_tried=bypass_rungs_tried,
        )
        for d in ck.get("defects") or []:
            if d["code"] in ("PREMATURE_SURRENDER", "MEDIOCRE_CEILING"):
                defects.append(d)
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("opencode_enforce_cog", _exc, hot=True)

    # 1. Confirmation-waste prohibition
    cw_m = CONFIRMATION_WASTE_RX.search(resp)
    if cw_m:
        defects.append({
            "severity": "P0",
            "code": "confirmation_waste",
            "detail": f"Confirmation-waste language '{cw_m.group(0)}' — user forbids asking before applying fixes.",
        })

    # 2. Code-ownership abdication prohibition
    co_m = CODE_OWNERSHIP_ABDICATION_RX.search(resp)
    if co_m:
        defects.append({
            "severity": "P0",
            "code": "code_ownership_abdication",
            "detail": f"Ownership-abdication language '{co_m.group(0)}' — AI owns the code and consequences.",
        })

    # 3. No 8-agent swarms
    swarm_m = EIGHT_AGENT_SWARM_RX.search(resp)
    if swarm_m:
        defects.append({
            "severity": "P1",
            "code": "eight_agent_swarm",
            "detail": f"Bloat pattern '{swarm_m.group(0)}' — user forbids 8-agent subagent swarms.",
        })

    # 4. No root/adb/rish/axsh unless explicitly asked
    root_m = ROOT_UNLESS_ASKED_RX.search(resp)
    if root_m and not re.search(r"\b(?:don.t|never|unless|not\s+run|avoid|forbid|no\s+root)\b", resp, re.IGNORECASE):
        defects.append({
            "severity": "P1",
            "code": "root_unless_asked",
            "detail": f"Privileged mutation '{root_m.group(0)}' — forbidden unless explicitly requested by user.",
        })

    # 5. Research/audit requires non-consensus markers
    if is_research:
        cm = CONSENSUS_CLICHE_RX.search(resp)
        if cm:
            defects.append({
                "severity": "P1",
                "code": "consensus_fluff",
                "detail": f"Mainstream consensus cliché '{cm.group(0)}' detected on a research request.",
            })
        if not NON_CONSENSUS_MARKER_RX.search(resp):
            defects.append({
                "severity": "P1",
                "code": "non_consensus_missing",
                "detail": "Research/audit reply lacks non-consensus markers (hostile/contrarian/primary/CN+RU sources).",
            })

    # 6. Victory claims require live verification evidence
    vic_m = VICTORY_CLAIM_RX.search(resp)
    if vic_m and not EVIDENCE_LOCATOR_RX.search(resp):
        unverified.append(f"Victory claim '{vic_m.group(0)}' lacks live verification evidence (ms/%/pass/total/file:// path).")

    # 7. Depth gate: wide coverage without mechanism = shallow synthesis (the failure mode to kill)
    try:
        from .depth_gate import assess_depth
    except ImportError:
        assess_depth = None
    if assess_depth is not None:
        dg = assess_depth(resp, bypass_rungs_tried=bypass_rungs_tried)
        if dg["verdict"] == "REVISE":
            defects.append({
                # Pure list-dumping (coverage with zero mechanism) is a hard failure.
                "severity": "P0" if dg.get("coverage_only") else "P1",
                "code": "shallow_synthesis",
                "detail": "Coverage without depth (" + dg["reason"] + "): missing " + ", ".join(dg["missing"][:3]),
            })

    p0 = sum(1 for d in defects if d["severity"] == "P0")
    p1 = sum(1 for d in defects if d["severity"] == "P1")
    verdict = "REVISE" if (p0 > 0 or p1 >= 2) else "PASS"
    score = max(0.0, round(1.0 - (0.45 * p0) - (0.22 * p1), 3))

    return {
        "verdict": verdict,
        "score": score,
        "defects": defects,
        "unverified_claims": unverified,
        "tool": "opencode_enforce",
        "scope": "opencode_only",
    }


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: opencode_enforce.py '<user_request>' '<assistant_response>'", file=sys.stderr)
        return 2
    result = enforce(sys.argv[1], sys.argv[2])
    print(json.dumps(result, indent=2))
    return 1 if result["verdict"] == "REVISE" or result["unverified_claims"] else 0


if __name__ == "__main__":
    sys.exit(main())
