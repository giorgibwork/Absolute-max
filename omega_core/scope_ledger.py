"""Deterministic Scope-Ledger Engine (`omega_core.scope_ledger`).

Code-level full-scope completion invariant (<2ms, 0 LLM tokens, 0 mid-work interruptions):
1. PreInvocation (`latch_turn_scope`): deterministically parses multi-part user goals
   (numbered steps, multi-clause action lists, explicit numeric counts) into `state/<conv_id>.scope.json`.
   Injects a compact, purely positive `<scope_ledger>` checklist ONLY when >=2 deliverables exist.
2. Stop Hook (`audit_scope_completion`): verifies that EVERY extracted deliverable (and any
   explicit target count) is actually covered by the assistant response + tool trace before allowing stop.
   Silently dropped items physically trigger `decision: "continue"` with the exact missing items named.

Pure DAG leaf: imports ONLY stdlib + __init__ + errors (ZERO circular imports).
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths, locked_file_op
from .errors import swallow as _omega_swallow

MAX_SCOPE_VETOES = 2

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "your", "you", "our", "are",
    "was", "were", "will", "would", "should", "could", "have", "has", "had", "not", "but",
    "all", "each", "every", "then", "than", "also", "just", "only", "make", "sure", "really",
    "very", "good", "well", "some", "more", "most", "want", "need", "like", "give", "show",
    "please", "help", "can", "does", "did", "what", "when", "where", "which", "who", "how",
    "why", "about", "after", "before", "over", "under", "between", "through", "using", "via",
    "them", "they", "their", "there", "here", "one", "two", "now", "right", "real", "full",
})

_ACTION_VERBS_RX = re.compile(
    r"\b(?:build|create|implement|fix|refactor|optimize|compile|deploy|host|verify|test|"
    r"audit|find|scrape|write|update|upgrade|add|remove|delete|wire|integrate|migrate|"
    r"configure|design|generate|run|ship|benchmark|measure|check|patch|clean|stage)\b",
    re.IGNORECASE,
)

_STEP_SPLIT_RX = re.compile(
    r"(?:^|\n|\s)(?:(?:step|phase|part|task)\s*\d+\s*[:.)-]|(?:\(\d+\)|\d+[.)])\s+)",
    re.IGNORECASE,
)

_COUNT_RX = re.compile(
    r"\b(?:all\s+)?([2-9]|1[0-5])\s+(?:real\s+|live\s+|custom\s+|uk\s+|local\s+|new\s+|distinct\s+)?"
    r"(?:implementations?|features?|modules?|targets?|businesses?|clinics?|sites?|demos?|previews?|"
    r"items?|steps?|fixes?|upgrades?|checks?|tests?|pages?|files?|endpoints?|tools?)\b",
    re.IGNORECASE,
)

_WORD_NUMS = {
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_WORD_COUNT_RX = re.compile(
    r"\b(?:all\s+)?(two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:real\s+|live\s+|custom\s+|uk\s+|local\s+|new\s+|distinct\s+)?"
    r"(?:implementations?|features?|modules?|targets?|businesses?|clinics?|sites?|demos?|previews?|"
    r"items?|steps?|fixes?|upgrades?|checks?|tests?|pages?|files?|endpoints?|tools?)\b",
    re.IGNORECASE,
)

_BLOCKER_RX = re.compile(
    r"\b(?:external\s+blocker|rate\s+limit|http\s+40[134]|429|captcha|offline|dns\s+failed|"
    r"permission\s+denied|unavailable|blocked\s+by)\b",
    re.IGNORECASE,
)

_QUESTION_ONLY_RX = re.compile(r"^\s*(?:how|what|why|when|where|who|is|are|can|could|do|does|did)\b[^!\n]{0,140}\??\s*$", re.I)


def _safe_cid(conv_id: str | None) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", str(conv_id or "default"))[:48] or "default"


def scope_state_path(conv_id: str, paths: OmegaPaths | None = None) -> str:
    p = paths or get_paths()
    ensure_dirs(p)
    return os.path.join(p.state_dir, f"{_safe_cid(conv_id)}.scope.json")


def _keywords(text: str) -> list[str]:
    toks = re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{2,}", text.lower())
    out: list[str] = []
    for t in toks:
        if t in _STOPWORDS or t in out:
            continue
        out.append(t)
        if len(out) >= 8:
            break
    return out


def extract_scope_items(user_request: str) -> dict[str, Any]:
    """Deterministically extract atomic deliverables and explicit target counts from a user prompt."""
    req = re.sub(r"<antigem-expansion\b[^>]*>[\s\S]*?</antigem-expansion>", " ", user_request or "", flags=re.I).strip()
    if len(req) < 24:
        return {"items": [], "target_count": 0, "count_label": ""}
    # Skip pure short questions with no action verbs
    if _QUESTION_ONLY_RX.match(req) and not _ACTION_VERBS_RX.search(req):
        return {"items": [], "target_count": 0, "count_label": ""}

    # 1. Detect explicit numeric count target (e.g., "5 real UK businesses", "all seven implementations")
    target_count = 0
    count_label = ""
    m_num = _COUNT_RX.search(req)
    if m_num:
        target_count = int(m_num.group(1))
        count_label = m_num.group(0).strip()
    else:
        m_w = _WORD_COUNT_RX.search(req)
        if m_w:
            target_count = _WORD_NUMS.get(m_w.group(1).lower(), 0)
            count_label = m_w.group(0).strip()

    # 2. Extract numbered/stepped items first
    raw_parts: list[str] = []
    step_matches = list(_STEP_SPLIT_RX.finditer(req))
    if len(step_matches) >= 2:
        for i, m in enumerate(step_matches):
            start = m.end()
            end = step_matches[i + 1].start() if i + 1 < len(step_matches) else len(req)
            seg = re.sub(r"\s+", " ", req[start:end]).strip(" .;,-")
            if len(seg) >= 12:
                raw_parts.append(seg[:140])
    else:
        # 3. Otherwise split multi-clause action requests on ", and ", " and then ", " then ", "; ", or ", " before action verbs
        clauses = re.split(
            r"(?:;\s*|\.\s+|\s+and\s+then\s+|\s+then\s+|,\s+and\s+|\s+and\s+(?=(?:build|create|implement|fix|refactor|optimize|compile|deploy|host|verify|test|audit|find|write|update|upgrade|add|remove|wire|integrate|run|ship|check|patch)\b)|,\s+(?=(?:build|create|implement|fix|refactor|optimize|compile|deploy|host|verify|test|audit|find|write|update|upgrade|add|remove|wire|integrate|run|ship|check|patch)\b))",
            req,
            flags=re.IGNORECASE,
        )
        for c in clauses:
            seg = re.sub(r"\s+", " ", c).strip(" .;,-")
            if len(seg) >= 10 and _ACTION_VERBS_RX.search(seg):
                raw_parts.append(seg[:140])

    # Deduplicate and require meaningful keywords
    items: list[dict[str, Any]] = []
    seen_kw: set[tuple[str, ...]] = set()
    for seg in raw_parts[:8]:
        kws = _keywords(seg)
        if not kws:
            continue
        sig = tuple(kws[:3])
        if sig in seen_kw:
            continue
        seen_kw.add(sig)
        items.append({"id": len(items) + 1, "text": seg, "keywords": kws})

    # Only activate ledger when there are >=2 distinct deliverables OR an explicit multi-item count >=2
    if len(items) < 2 and target_count < 2:
        return {"items": [], "target_count": 0, "count_label": ""}
    if not items and target_count >= 2:
        items.append({"id": 1, "text": count_label, "keywords": _keywords(req)})

    return {"items": items, "target_count": target_count, "count_label": count_label}


def load_scope_ledger(conv_id: str, paths: OmegaPaths | None = None) -> dict[str, Any]:
    cid = _safe_cid(conv_id)
    sp = scope_state_path(cid, paths)
    if os.path.isfile(sp):
        try:
            with open(sp, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                return d
        except Exception as _exc:
            _omega_swallow("scope_load", _exc, hot=True)
    return {"conv_id": cid, "turn_hash": "", "items": [], "target_count": 0, "count_label": "", "vetoes": 0, "updated_at": 0}


def latch_turn_scope(
    conv_id: str,
    turn_hash: str,
    user_request: str,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Parse & persist the current turn's complete deliverable ledger (<1ms, flock-safe)."""
    cid = _safe_cid(conv_id)
    if cid == "default":
        return {"conv_id": cid, "items": [], "target_count": 0, "count_label": ""}
    sp = scope_state_path(cid, paths)

    def _op() -> dict[str, Any]:
        cur = load_scope_ledger(cid, paths)
        if cur.get("turn_hash") == turn_hash:
            return cur
        parsed = extract_scope_items(user_request)
        nxt = {
            "conv_id": cid,
            "turn_hash": turn_hash,
            "items": parsed["items"],
            "target_count": parsed["target_count"],
            "count_label": parsed["count_label"],
            "vetoes": 0,
            "updated_at": int(time.time()),
        }
        atomic_json_write(sp, nxt)
        return nxt

    try:
        return locked_file_op(sp + ".lock", _op)
    except Exception as _exc:
        _omega_swallow("scope_latch", _exc, hot=True)
        return {"conv_id": cid, "items": [], "target_count": 0, "count_label": ""}


def render_scope_ledger(conv_id: str, paths: OmegaPaths | None = None) -> str:
    """Render compact positive-action <scope_ledger> checklist (zero negative-priming words)."""
    cid = _safe_cid(conv_id)
    if cid == "default":
        return ""
    st = load_scope_ledger(cid, paths)
    items = st.get("items") or []
    tc = int(st.get("target_count") or 0)
    if len(items) < 2 and tc < 2:
        return ""
    parts = " | ".join(f"({it['id']}) {it['text'][:95]}" for it in items[:6])
    cnt_note = f" [target={st.get('count_label')}]" if tc >= 2 and st.get("count_label") else ""
    return (
        f"<scope_ledger items={len(items)}{cnt_note}>"
        f"Complete and verify every deliverable end-to-end: {parts}"
        "</scope_ledger>"
    )


def _count_evidenced_entries(draft: str) -> int:
    """Count distinct numbered/bulleted items or headings in a reply for explicit-count verification."""
    numbered = re.findall(r"^\s*(?:\d+[.)]|###?\s+\d+[.)])\s+\S", draft, re.MULTILINE)
    bullets = re.findall(r"^\s*[-*•]\s+\*\*[^*]+\*\*", draft, re.MULTILINE)
    return max(len(numbered), len(bullets))


def audit_scope_completion(
    conv_id: str,
    draft_response: str,
    tool_events: list[str] | None = None,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Deterministic Stop-hook scope verifier (<1ms): blocks if any requested deliverable was silently dropped."""
    cid = _safe_cid(conv_id)
    if cid == "default":
        return {"block": False, "missing": []}
    st = load_scope_ledger(cid, paths)
    items = st.get("items") or []
    tc = int(st.get("target_count") or 0)
    if len(items) < 2 and tc < 2:
        return {"block": False, "missing": []}

    draft = (draft_response or "").strip()
    if len(draft) < 40:
        return {"block": False, "missing": []}

    # If the reply explicitly documents a verified external blocker, do not false-veto
    if _BLOCKER_RX.search(draft):
        return {"block": False, "missing": [], "external_blocker_cited": True}

    corpus = (draft + "\n" + "\n".join(tool_events or [])).lower()
    missing: list[dict[str, Any]] = []
    for it in items:
        kws = [k.lower() for k in (it.get("keywords") or []) if k]
        if not kws:
            continue
        hits = sum(1 for k in kws if k in corpus)
        needed = 1 if len(kws) <= 2 else 2
        if hits < needed:
            missing.append(it)

    under_count = False
    evidenced_n = _count_evidenced_entries(draft)
    if tc >= 3 and evidenced_n > 0 and evidenced_n < tc:
        # Also allow inline "7/7" or "all 7" verified proof when items are summarized in a table/pass count
        if not re.search(rf"\b{tc}\s*/\s*{tc}\b", draft):
            under_count = True

    if not missing and not under_count:
        return {"block": False, "missing": [], "covered": len(items)}

    vetoes = int(st.get("vetoes") or 0)
    if vetoes >= MAX_SCOPE_VETOES:
        return {"block": False, "missing": missing, "under_count": under_count, "capped": True}

    sp = scope_state_path(cid, paths)

    def _bump() -> None:
        cur = load_scope_ledger(cid, paths)
        cur["vetoes"] = int(cur.get("vetoes") or 0) + 1
        atomic_json_write(sp, cur)

    try:
        locked_file_op(sp + ".lock", _bump)
    except Exception as _exc:
        _omega_swallow("scope_veto_bump", _exc, hot=True)

    reasons: list[str] = []
    if missing:
        miss_txt = " | ".join(f"({m['id']}) {m['text'][:80]}" for m in missing[:4])
        reasons.append(f"{len(missing)}/{len(items)} requested deliverables still unaddressed: {miss_txt}")
    if under_count:
        reasons.append(f"requested {st.get('count_label') or tc} items but only {evidenced_n} evidenced")

    return {
        "block": True,
        "missing": missing,
        "under_count": under_count,
        "reason": "[OMEGA Scope Ledger -> VETO] " + "; ".join(reasons) + ". Complete and verify every item before stopping.",
    }
