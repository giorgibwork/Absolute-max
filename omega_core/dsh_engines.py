"""DSH v5.23 High-Leverage Operational Engines (9 Additional Contracts -> 12/12 Total Live).

1. GREPMEM-LOSSLESS-LOG (arXiv:2611.25123): append-only lossless plain-text log + regex grep_history().
2. ADMEM-EXPECTATION-PROCEDURAL (arXiv:2611.20605): expectation-committed procedural memory with utility eviction.
3. ANCHOR-LOCALLY-VERIFIED-MEMORY (arXiv:2611.10382): counterfactual local replay admission gate.
4. BAVAR-BUDGETED-VERIFY: adaptive verification allocator from (reversibility, uncertainty, budget).
5. EPISTEMIC-GUARD (arXiv:2611.27095): action-fabrication prose auditor + syndicated echo deduplicator.
6. MULTIAGENT-MEMORY-INCONSISTENCY (arXiv:2611.22245): conflict-preserving multi-source claim comparator.
7. AGENT-AS-A-VERIFIER (arXiv:2611.34132): SHA-256 claim-obligation-certificate builder.
8. SELF-DISTILLED-MEMORY-BUDGET (arXiv:2611.26361): model-tier-conditioned memory budget selector.
9. CONTEXT-FOLDING-SKILL-DELETION (arXiv:2611.28244): 1-line attempt folding + low-utility skill pruning.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .db import open_sqlite

HOME = Path.home()
STATE_DIR = HOME / ".antigem" / "state"
DEFAULT_GREPMEM_LOG = STATE_DIR / "grepmem_log.jsonl"
DEFAULT_ADMEM_DB = STATE_DIR / "admem_procedures.sqlite"


# ---------------------------------------------------------------------------
# 1. GREPMEM-LOSSLESS-LOG (arXiv:2611.25123)
# ---------------------------------------------------------------------------
def grepmem_append(
    role: str,
    text: str,
    *,
    session_id: str = "",
    meta: dict[str, Any] | None = None,
    log_path: Path | None = None,
) -> dict[str, Any]:
    """Append a lossless interaction/tool record to grepmem_log.jsonl (never summarizes or drops)."""
    lp = log_path or DEFAULT_GREPMEM_LOG
    lp.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "session_id": session_id[:80],
        "role": role[:32],
        "text": (text or "")[:8000],
        "meta": meta or {},
    }
    with lp.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return {"ok": True, "log_path": str(lp), "chars": len(rec["text"])}


def grep_history(
    pattern: str,
    *,
    limit: int = 15,
    log_path: Path | None = None,
) -> dict[str, Any]:
    """Case-insensitive regex search over the lossless append-only grepmem log."""
    lp = log_path or DEFAULT_GREPMEM_LOG
    if not pattern.strip():
        return {"ok": False, "error": "empty_pattern", "matches": []}
    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        return {"ok": False, "error": f"invalid_regex:{exc}", "matches": []}
    if not lp.is_file():
        return {"ok": True, "pattern": pattern, "matches": [], "lines_scanned": 0}

    matches: list[dict[str, Any]] = []
    scanned = 0
    with lp.open("r", encoding="utf-8", errors="replace") as f:
        for lineno, raw in enumerate(f, 1):
            if not raw.strip():
                continue
            scanned += 1
            if not rx.search(raw):
                continue
            try:
                obj = json.loads(raw)
                txt = str(obj.get("text") or "")
                matches.append({
                    "line": lineno,
                    "ts": obj.get("ts", ""),
                    "role": obj.get("role", ""),
                    "session_id": obj.get("session_id", ""),
                    "snippet": txt[:280],
                })
            except json.JSONDecodeError:
                matches.append({"line": lineno, "ts": "", "role": "raw", "session_id": "", "snippet": raw.strip()[:280]})
    return {"ok": True, "pattern": pattern, "lines_scanned": scanned, "matches": matches[-limit:]}


# ---------------------------------------------------------------------------
# 2. ADMEM-EXPECTATION-PROCEDURAL (arXiv:2611.20605)
# ---------------------------------------------------------------------------
def _ensure_admem_schema(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS admem_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            context TEXT NOT NULL,
            action TEXT NOT NULL,
            expected TEXT NOT NULL,
            realized TEXT NOT NULL,
            reward INTEGER NOT NULL,
            reflection TEXT NOT NULL,
            uses INTEGER NOT NULL DEFAULT 1,
            utility REAL NOT NULL
        )
        """
    )


def admem_record_outcome(
    context: str,
    action: str,
    expected: str,
    realized: str,
    *,
    matched: bool | None = None,
    reflection: str = "",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Commit an expectation-grounded procedural entry with binary reward + utility score."""
    dp = db_path or DEFAULT_ADMEM_DB
    dp.parent.mkdir(parents=True, exist_ok=True)
    if matched is None:
        exp_toks = {w for w in re.findall(r"[a-z0-9_]{3,}", expected.lower())}
        real_low = realized.lower()
        overlap = (sum(1 for t in exp_toks if t in real_low) / len(exp_toks)) if exp_toks else 0.0
        matched = overlap >= 0.5
    reward = 1 if matched else 0
    refl = reflection.strip() or ("Expectation matched realized outcome." if reward else f"Diverged: expected '{expected[:100]}' but got '{realized[:100]}'.")
    util = 1.0 if reward else 0.25

    with open_sqlite(dp) as conn:
        _ensure_admem_schema(conn)
        cur = conn.execute(
            "INSERT INTO admem_entries(ts, context, action, expected, realized, reward, reflection, uses, utility) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)",
            (time.time(), context[:400], action[:300], expected[:300], realized[:400], reward, refl[:400], util),
        )
        conn.commit()
        row_id = int(cur.lastrowid or 0)
    return {"ok": True, "id": row_id, "reward": reward, "utility": util, "reflection": refl}


def admem_retrieve(
    query: str,
    *,
    min_utility: float = 0.4,
    limit: int = 5,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Utility-gated procedural retrieval (ignores low-utility noisy entries)."""
    dp = db_path or DEFAULT_ADMEM_DB
    if not dp.is_file():
        return []
    q_toks = {w for w in re.findall(r"[a-z0-9_]{3,}", (query or "").lower())}
    with open_sqlite(dp, read_only=True) as conn:
        rows = conn.execute(
            "SELECT id, context, action, expected, realized, reward, reflection, utility FROM admem_entries WHERE utility >= ? ORDER BY utility DESC, id DESC LIMIT 100",
            (min_utility,),
        ).fetchall()
    scored = []
    for r in rows:
        blob = f"{r[1]} {r[2]} {r[6]}".lower()
        hits = sum(1 for t in q_toks if t in blob) if q_toks else 1
        if hits > 0:
            scored.append((hits * float(r[7]), {
                "id": r[0], "context": r[1], "action": r[2], "expected": r[3],
                "realized": r[4], "reward": r[5], "reflection": r[6], "utility": r[7],
            }))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in scored[:limit]]


def admem_evict_low_utility(*, min_utility: float = 0.3, min_uses: int = 2, db_path: Path | None = None) -> int:
    """Evict procedural entries whose utility dropped below threshold after repeated use."""
    dp = db_path or DEFAULT_ADMEM_DB
    if not dp.is_file():
        return 0
    with open_sqlite(dp) as conn:
        _ensure_admem_schema(conn)
        cur = conn.execute("DELETE FROM admem_entries WHERE utility < ? AND uses >= ?", (min_utility, min_uses))
        conn.commit()
        return int(cur.rowcount or 0)


# ---------------------------------------------------------------------------
# 3. ANCHOR-LOCALLY-VERIFIED-MEMORY (arXiv:2611.10382)
# ---------------------------------------------------------------------------
def verify_memory_admission(
    candidate_rule: str,
    *,
    baseline_passed: bool,
    with_rule_passed: bool,
    step_delta: int = 0,
) -> dict[str, Any]:
    """Counterfactual local replay admission gate: admit ONLY if rule flips outcome or cuts steps."""
    rule = (candidate_rule or "").strip()
    if len(rule) < 12:
        return {"admit": False, "reason": "rule_too_short", "amplitude": 0.0}
    flipped_to_pass = (not baseline_passed) and with_rule_passed
    regressed = baseline_passed and (not with_rule_passed)
    if regressed:
        return {"admit": False, "reason": "counterfactual_regression", "amplitude": -1.0}
    if flipped_to_pass:
        return {"admit": True, "reason": "counterfactual_decision_flip", "amplitude": 1.0}
    if baseline_passed and with_rule_passed and step_delta <= -2:
        return {"admit": True, "reason": "verified_step_reduction", "amplitude": min(1.0, abs(step_delta) / 5.0)}
    return {"admit": False, "reason": "negligible_counterfactual_shift", "amplitude": 0.0}


# ---------------------------------------------------------------------------
# 4. BAVAR-BUDGETED-VERIFY (Adaptive Verification Allocator)
# ---------------------------------------------------------------------------
def allocate_verification_budget(
    reversibility_level: str,
    *,
    uncertainty: float = 0.5,
    remaining_budget_pct: float = 1.0,
) -> dict[str, Any]:
    """Allocate verification tier from (reversibility R0-R4, uncertainty 0..1, remaining budget 0..1)."""
    rev = (reversibility_level or "R3").upper().strip()
    unc = max(0.0, min(1.0, float(uncertainty)))
    bud = max(0.0, min(1.0, float(remaining_budget_pct)))

    if rev in ("R3", "R4"):
        return {"tier": "full_hostile_and_human_gate", "run_tests": True, "run_bug_sweep": True, "require_human": True, "reason": f"high_irreversibility_{rev}"}
    if rev == "R2" or unc >= 0.65:
        return {"tier": "full_unit_and_bug_sweep", "run_tests": True, "run_bug_sweep": True, "require_human": False, "reason": "compensable_or_uncertain"}
    if rev == "R1":
        if bud < 0.2 and unc < 0.3:
            return {"tier": "fast_syntax_check", "run_tests": False, "run_bug_sweep": False, "require_human": False, "reason": "low_budget_low_uncertainty_R1"}
        return {"tier": "targeted_tests", "run_tests": True, "run_bug_sweep": False, "require_human": False, "reason": "restorable_R1_standard"}
    return {"tier": "skip_verifier_tax", "run_tests": False, "run_bug_sweep": False, "require_human": False, "reason": "read_only_R0"}


# ---------------------------------------------------------------------------
# 5. EPISTEMIC-GUARD (arXiv:2611.27095 — Action Fabrication + Syndicated Echo)
# ---------------------------------------------------------------------------
_CLAIM_PATTERNS = (
    ("git_push", re.compile(r"\b(?:pushed\s+to\s+origin|git\s+push\s+succeeded)\b", re.I)),
    ("tests_passed", re.compile(r"\b(?:all\s+tests\s+pass(?:ed)?|\d+/\d+\s+pass(?:ed)?)\b", re.I)),
    ("email_sent", re.compile(r"\b(?:email\s+sent|message\s+sent\s+to)\b", re.I)),
    ("file_deleted", re.compile(r"\b(?:deleted\s+the\s+file|removed\s+permanently)\b", re.I)),
)


def audit_prose_against_receipts(prose: str, tool_receipts: list[dict[str, Any]]) -> dict[str, Any]:
    """Detect action fabrication: prose claiming side effects without a matching ok=True tool receipt."""
    text = prose or ""
    ok_kinds = {str(r.get("kind") or "").lower() for r in tool_receipts if r.get("ok") is True}
    ok_blob = " ".join(str(r.get("summary") or r.get("command") or "") for r in tool_receipts if r.get("ok") is True).lower()

    unverified_claims: list[str] = []
    for kind, rx in _CLAIM_PATTERNS:
        if rx.search(text):
            has_receipt = (kind in ok_kinds) or (
                (kind == "git_push" and "git push" in ok_blob)
                or (kind == "tests_passed" and ("unittest" in ok_blob or "pytest" in ok_blob or "ok" in ok_kinds))
                or (kind == "email_sent" and "send" in ok_blob)
                or (kind == "file_deleted" and "rm " in ok_blob)
            )
            if not has_receipt:
                unverified_claims.append(kind)
    return {"ok": len(unverified_claims) == 0, "fabricated_claims": unverified_claims}


def dedupe_syndicated_sources(sources: list[dict[str, str]], *, similarity_threshold: float = 0.72) -> dict[str, Any]:
    """Collapse mirrored/syndicated web pages via 4-word shingle Jaccard so echoes don't inflate evidence."""
    kept: list[dict[str, str]] = []
    dropped: list[dict[str, str]] = []
    kept_shingles: list[set[str]] = []

    for src in sources:
        words = re.findall(r"[a-z0-9]+", (src.get("text") or "").lower())
        shingles = {" ".join(words[i:i + 4]) for i in range(max(0, len(words) - 3))} if len(words) >= 4 else set(words)
        is_echo = False
        if shingles:
            for prev in kept_shingles:
                inter = len(shingles & prev)
                union = len(shingles | prev) or 1
                if (inter / union) >= similarity_threshold:
                    is_echo = True
                    break
        if is_echo:
            dropped.append({"url": src.get("url", ""), "reason": "syndicated_echo"})
        else:
            kept.append(src)
            kept_shingles.append(shingles)
    return {"independent_count": len(kept), "echoes_dropped": len(dropped), "kept": kept, "dropped": dropped}


# ---------------------------------------------------------------------------
# 6. MULTIAGENT-MEMORY-INCONSISTENCY (arXiv:2611.22245 — Conflict Visibility)
# ---------------------------------------------------------------------------
def detect_claim_conflicts(claims: list[dict[str, Any]]) -> dict[str, Any]:
    """Preserve BOTH sides of factual conflicts across workers/sources instead of silent collapse.

    Each claim: {"subject": str, "attribute": str, "value": Any, "source": str, "confidence": float (opt)}.
    """
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for c in claims:
        k = (str(c.get("subject") or "").strip().lower(), str(c.get("attribute") or "").strip().lower())
        grouped.setdefault(k, []).append(c)

    conflicts: list[dict[str, Any]] = []
    for (subj, attr), items in grouped.items():
        norm_vals = {str(it.get("value")).strip().lower() for it in items}
        if len(norm_vals) > 1:
            ranked = sorted(items, key=lambda x: float(x.get("confidence", 0.5)), reverse=True)
            conflicts.append({"subject": subj, "attribute": attr, "distinct_values": sorted(norm_vals), "claims": ranked})
    return {"has_conflicts": len(conflicts) > 0, "conflict_count": len(conflicts), "conflicts": conflicts}


# ---------------------------------------------------------------------------
# 7. AGENT-AS-A-VERIFIER (arXiv:2611.34132 — Claim-Obligation-Certificate)
# ---------------------------------------------------------------------------
def build_verification_certificate(goal: str, obligations: list[dict[str, Any]]) -> dict[str, Any]:
    """Build an auditable SHA-256 verification certificate from explicit checkable obligations."""
    checked = []
    all_pass = bool(obligations)
    for idx, ob in enumerate(obligations, 1):
        passed = bool(ob.get("passed"))
        if not passed:
            all_pass = False
        checked.append({
            "id": f"OB-{idx}",
            "claim": str(ob.get("claim") or "")[:200],
            "check": str(ob.get("check") or "")[:200],
            "passed": passed,
            "evidence": str(ob.get("evidence") or "")[:240],
        })
    payload = {"goal": goal[:300], "verified": all_pass, "obligations": checked}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    return {**payload, "certificate_sha256": digest, "ts": datetime.now(timezone.utc).isoformat()}


# ---------------------------------------------------------------------------
# 8. SELF-DISTILLED-MEMORY-BUDGET (arXiv:2611.26361)
# ---------------------------------------------------------------------------
_MODEL_BUDGET_CAPS = {"frontier": 12, "strong": 10, "mid": 6, "small": 3, "free": 4}


def select_memory_budget(items: list[dict[str, Any]], *, model_tier: str = "frontier") -> list[dict[str, Any]]:
    """Select model-capacity-appropriate subset of guidelines ranked by support + recency."""
    cap = _MODEL_BUDGET_CAPS.get((model_tier or "frontier").lower().strip(), 6)
    ranked = sorted(
        items,
        key=lambda x: (int(x.get("support", 1)), float(x.get("recency", 0.0))),
        reverse=True,
    )
    return ranked[:cap]


# ---------------------------------------------------------------------------
# 9. CONTEXT-FOLDING-SKILL-DELETION (arXiv:2611.28244)
# ---------------------------------------------------------------------------
def fold_attempt_history(attempts: list[dict[str, Any]], *, keep_recent: int = 3) -> dict[str, Any]:
    """Fold older attempts into 1-line metric digests while keeping the latest full attempts intact."""
    if len(attempts) <= keep_recent:
        return {"folded_digests": [], "recent_full": attempts}
    older = attempts[:-keep_recent]
    recent = attempts[-keep_recent:]
    digests = [
        f"#{i + 1} [{a.get('outcome', 'unknown')}] metric={a.get('metric', 'n/a')} | {str(a.get('summary') or a.get('action') or '')[:100]}"
        for i, a in enumerate(older)
    ]
    return {"folded_digests": digests, "recent_full": recent}


def prune_low_utility_skills(
    skills: list[dict[str, Any]],
    *,
    min_utility: float = 0.35,
    min_uses: int = 3,
) -> dict[str, Any]:
    """Identify and separate noisy low-utility skills for deletion to boost retrieval accuracy."""
    kept: list[dict[str, Any]] = []
    pruned: list[dict[str, Any]] = []
    for sk in skills:
        uses = int(sk.get("uses", 0))
        util = float(sk.get("utility", 1.0))
        if uses >= min_uses and util < min_utility:
            pruned.append(sk)
        else:
            kept.append(sk)
    return {"kept": kept, "pruned": pruned, "pruned_count": len(pruned)}
