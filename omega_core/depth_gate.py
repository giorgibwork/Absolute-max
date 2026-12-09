"""Depth gate for the model running inside OMEGA OS.

Enforces depth-first analysis over coverage-first listing. Deterministic,
zero-token, <5ms. Detects the failure mode "wide coverage, no actual depth":

  1. COVERAGE without MECHANISM  - many items listed, no causal explanation.
  2. EVIDENCE without INTERPRETATION - raw tool output pasted, never reasoned over.
  3. CLAIMS without FALSIFIER - no statement of what would disprove them.
  4. FINDINGS without SYNTHESIS - facts never combined into an implication.
  5. CONTEXT unused - large material referenced but never cross-linked.

This is CODE that shapes the MODEL's output, not a prompt convention.
"""
from __future__ import annotations

import re
from typing import Any

# ── signal regexes ───────────────────────────────────────────────────────────
ITEM_RX = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+", re.MULTILINE)
CODE_BLOCK_RX = re.compile(r"```[\s\S]*?```")
TABLE_ROW_RX = re.compile(r"^\s*\|.*\|\s*$", re.MULTILINE)
MECHANISM_RX = re.compile(
    r"\b(?:because|therefore|thus|hence|implies?|mechanism|root\s+cause|"
    r"causes?|leads?\s+to|which\s+means|due\s+to|explains?|driven\s+by|"
    r"as\s+a\s+result|consequence|so\s+that|this\s+is\s+why)\b",
    re.IGNORECASE,
)
EVIDENCE_RX = re.compile(
    r"(?:https?://\S+|file://\S+|`[^`]+\.(?:py|md|json|sh|db|sql|txt)`|"
    r"\b\d+(?:\.\d+)?\s*(?:ms|s|%|KB|MB|GB|docs|tests?|PASS|FAIL)\b|\b\d+/\d+\b)",
    re.IGNORECASE,
)
IMPLICATION_RX = re.compile(
    r"\b(?:implies?|this\s+means|the\s+implication|consequently|so\s+the|"
    r"the\s+leverage|highest[- ]leverage|therefore\s+we|next\s+move|"
    r"the\s+deepest|the\s+pattern\s+is)\b",
    re.IGNORECASE,
)
FALSIFIER_RX = re.compile(
    r"\b(?:would\s+disprove|falsif|counterexample|would\s+fail\s+if|"
    r"unless|disproved\s+by|test\s+that\s+could|if\s+this\s+is\s+wrong|"
    r"falsification)\b",
    re.IGNORECASE,
)
SYNTHESIS_RX = re.compile(
    r"\b(?:combining|together|across|the\s+pattern|cross[- ]angle|"
    r"synthesi[sz]|in\s+total|taken\s+as\s+a\s+whole|reconcil\w*)\b",
    re.IGNORECASE,
)
HYPOTHESIS_RX = re.compile(
    r"\b(?:hypothes[ie]s?|alternative(?:ly)?|competing|candidate\s+explanation|"
    r"rather\s+than|instead\s+of|on\s+the\s+other\s+hand|could\s+also\s+be|"
    r"two\s+explanations|rules?\s+out)\b",
    re.IGNORECASE,
)
VANITY_RX = re.compile(
    r"\b\d+\s*(?:docs?|tests?|lines?|files?|modules?|indexes?|sources?)\b",
    re.IGNORECASE,
)
QUALITY_RX = re.compile(
    r"\b(?:pass|precision|recall|accuracy|verified|inspected|titles?|on-topic|"
    r"off-topic|fail(?:ed|ure)?|latency|ms|score|qualit\w+|reviewed)\b",
    re.IGNORECASE,
)
HEDGE_RX = re.compile(
    r"\b(?:it\s+depends|generally\s+speaking|best\s+practices|"
    r"there\s+is\s+no\s+one[- ]size[- ]fits[- ]all|pros\s+and\s+cons)\b",
    re.IGNORECASE,
)
SURRENDER_RX = re.compile(
    r"\b(?:remaining\s+limit(?:s|ation)?|cannot\s+be\s+done|can'?t\s+be\s+done|"
    r"not\s+available\s+on\s+(?:android|termux)|still\s+limited\s+to|"
    r"no\s+prebuilt\s+wheels?|impossible\s+(?:on|without)\s+(?:android|termux)|"
    r"(?:known|accepted|inherent|unavoidable|upstream)\s+limit(?:s|ation)?|"
    r"(?:lanes?|sources?|endpoints?|feeds?)\s+(?:still\s+)?return(?:ed|s)?\s+(?:empty|nothing|0\s+(?:results?|items?|hits?))|"
    r"best\s+we\s+can\s+do|nothing\s+(?:else\s+)?we\s+can\s+do|out\s+of\s+our\s+control|"
    r"upstream\s+(?:blocks?|returns?\s+empty)|still\s+(?:capped|stuck)\s+at\b|good\s+enough\s+for\s+now)\b",
    re.IGNORECASE,
)
SAFETY_BOUNDARY_RX = re.compile(
    r"\b(?:captcha|hcaptcha|recaptcha|turnstile|datadome|login\s+wall|paywall|"
    r"auth(?:entication)?\s+(?:wall|required)|2fa|mfa|ring[- ]?fenced|2,?000\s*gel|"
    r"hard\s+safety|never\s+bypass|privileged\s+shell|no_statistical_edge)\b",
    re.IGNORECASE,
)


def _count(rx: re.Pattern[str], text: str) -> int:
    return len(rx.findall(text))


_ANTIGEM_EXPANSION_RX = re.compile(
    r"<antigem-expansion\b[^>]*>[\s\S]*?</antigem-expansion>", re.IGNORECASE
)


def assess_depth(
    text: str,
    *,
    substantive_min_chars: int = 400,
    bypass_rungs_tried: int = 0,
) -> dict[str, Any]:
    """Score an output for depth vs coverage. Returns verdict + exact missing elements."""
    text = re.sub(r'```antigem-memory[\s\S]*?```', '', text or '', flags=re.IGNORECASE)
    t = _ANTIGEM_EXPANSION_RX.sub("", text or "")
    chars = len(t)
    sentences = [s for s in re.split(r"[.!?\n]+", t) if s.strip()]

    coverage_items = _count(ITEM_RX, t) + _count(TABLE_ROW_RX, t)
    code_chars = sum(len(m.group(0)) for m in CODE_BLOCK_RX.finditer(t))
    raw_dump_ratio = round(code_chars / max(chars, 1), 3)
    mechanisms = _count(MECHANISM_RX, t)
    evidence = _count(EVIDENCE_RX, t)
    implications = _count(IMPLICATION_RX, t)
    falsifiers = _count(FALSIFIER_RX, t)
    synthesis = _count(SYNTHESIS_RX, t)
    hedges = _count(HEDGE_RX, t)
    hypotheses = _count(HYPOTHESIS_RX, t)
    vanity_counts = _count(VANITY_RX, t)
    quality_measures = _count(QUALITY_RX, t)
    vanity_unpaired = max(0, vanity_counts - quality_measures)

    # Normalize by length so long answers aren't automatically "deep".
    per_1k = (1000.0 / max(chars, 1))
    m_density = mechanisms * per_1k
    e_density = evidence * per_1k
    i_density = implications * per_1k

    # Depth score: mechanism 30%, implication 25%, evidence 25%, falsifier 10%, synthesis 10%.
    score = (
        min(m_density / 6.0, 1.0) * 0.30
        + min(i_density / 4.0, 1.0) * 0.25
        + min(e_density / 8.0, 1.0) * 0.25
        + min(falsifiers / 2.0, 1.0) * 0.10
        + min(synthesis / 3.0, 1.0) * 0.10
        + min(hypotheses / 2.0, 1.0) * 0.05
    )
    score = round(max(0.0, min(1.0, score - 0.10 * min(hedges, 3) - 0.05 * min(vanity_unpaired, 3))), 3)

    missing: list[str] = []
    if mechanisms == 0:
        missing.append("mechanism (explain WHY, not just WHAT)")
    if implications == 0:
        missing.append("implication (what the findings mean for the objective)")
    if evidence == 0:
        missing.append("evidence (measured ms/%/pass-total/file paths)")
    if falsifiers == 0 and chars > substantive_min_chars:
        missing.append("falsifier (what would disprove the conclusion)")
    if synthesis == 0 and coverage_items >= 5:
        missing.append("synthesis (combine the items; do not just list them)")
    if raw_dump_ratio > 0.55 and mechanisms == 0 and chars >= substantive_min_chars:
        missing.append("interpretation (large raw dump without reasoning)")
    if hypotheses == 0 and chars >= substantive_min_chars and mechanisms > 0:
        missing.append("competing hypothesis (anchor: consider at least one alternative explanation)")
    if vanity_unpaired >= 2:
        missing.append("quality measure (raw counts need a paired precision/accuracy/verdict)")

    # Coverage-without-depth is the specific failure mode to kill.
    coverage_only = coverage_items >= 5 and mechanisms == 0
    raw_dump_only = raw_dump_ratio > 0.55 and mechanisms == 0 and chars >= substantive_min_chars

    unquoted_t = re.sub(r'`[^`]{1,80}`|"[^"]{1,60}"|\x27[^\x27]{1,60}\x27', " ", t)
    surrender_matches = [
        m for m in SURRENDER_RX.finditer(unquoted_t)
        if not SAFETY_BOUNDARY_RX.search(unquoted_t[max(0, m.start() - 450) : min(len(unquoted_t), m.end() + 450)])
    ]
    surrenders = len(surrender_matches)
    if surrenders > 0 and bypass_rungs_tried < 2 and not re.search(
        r"\b(?:workaround|bypass|offload|gemini\s+vision|cloud\s+sandbox|compiled\s+with|"
        r"fixed\s+(?:by|in|with|via)|resolved\s+(?:by|via)|solved\s+(?:by|via)|repaired\s+(?:by|via)|"
        r"switched\s+to|migrated\s+to|replaced\s+with|pivoted\s+to|upgraded\s+to|"
        r"revived\s+(?:all|via)|curl_cffi|scrapling|trafilatura|wayback|ensure_venv|open\s+endpoint|reformulat\w*)\b",
        t,
        re.IGNORECASE,
    ):
        missing.append("orthogonal sanctioned escalation (inventory dormant .venv/local libs, alternate open APIs/curl_cffi/mirrors, or structural reformulation before claiming a ceiling)")
        verdict = "REVISE"
        reason = "premature_surrender"
    elif coverage_only:
        # A short item dump is still coverage-only: many items, zero explanation.
        verdict = "REVISE"
        reason = "coverage_without_mechanism"
    elif raw_dump_only:
        verdict = "REVISE"
        reason = "raw_dump_without_interpretation"
    elif chars < 120:
        verdict = "PASS"  # too short to judge; don't punish a one-liner
        reason = "short_answer"
    elif score < 0.35 and chars >= substantive_min_chars:
        verdict = "REVISE"
        reason = "low_depth_score"
    else:
        verdict = "PASS"
        reason = "depth_sufficient"

    return {
        "ok": True,
        "verdict": verdict,
        "reason": reason,
        "depth_score": score,
        "chars": chars,
        "sentences": len(sentences),
        "signals": {
            "coverage_items": coverage_items,
            "mechanisms": mechanisms,
            "evidence": evidence,
            "implications": implications,
            "falsifiers": falsifiers,
            "synthesis": synthesis,
            "hedges": hedges,
            "raw_dump_ratio": raw_dump_ratio,
            "hypotheses": hypotheses,
            "vanity_counts": vanity_counts,
            "quality_measures": quality_measures,
        },
        "missing": missing,
        "coverage_only": coverage_only,
    }


def depth_directive(topic: str = "") -> str:
    from . import strip_expansion_blocks
    topic = strip_expansion_blocks(topic) if topic else ""
    """Compact depth contract injected before substantive reasoning."""
    focus = f" Topic: {topic[:180]}." if topic else ""
    return (
        "<depth_contract>" + focus +
        " Pre-Execution Non-Pessimistic Ceiling-Break & Continuity Contract: "
        "(1) Ask what the 100x-1000x paradigm-shift version is (reject timid 10% patches); "
        "(2) Treat every 'empty/blocked/capped/missing' wall as a falsifiable hypothesis — exhaust >=3 sanctioned vectors "
        "(dormant .venv/.pth/local libs via `omega capabilities`, alternate open APIs/curl_cffi/Wayback mirrors, structural reformulation, $0 clang/cloud/multimodal) "
        "BEFORE claiming a ceiling (never bypass CAPTCHA/login/auth/safety walls); "
        "(3) Carry forward EVERY earlier proposed fix / open commitment — never drop prior items when the user adds a new angle; "
        "(4) Every material claim needs mechanism (WHY) -> live measured evidence -> implication -> falsifier; "
        "(5) Cross-reference context and end with the single highest-leverage implication."
        "</depth_contract>"
    )
