"""Automatic Fail-Loud Intent Executor for OMEGA (agy + OpenCode + CLI).

Detects user intent on Turn 1 without babysitting, runs the matching mechanical
command (`bug_sweep` for code/debug/audit, or local-first FTS5 + bounded live
primary-source discovery + hard user constraints injection for build/research/
optimize/master in ANY domain), and NEVER fails silently: every genuine error is
logged to `auto_intent_errors.jsonl` and surfaced loudly in `<omega_auto_error>`.
"""
from __future__ import annotations

from datetime import datetime, UTC
import json
import os
from pathlib import Path
import re
import time
from typing import Any

from .errors import swallow as _omega_swallow

HOME = Path.home()
DEFAULT_STATE_DIR = HOME / ".antigem" / "state"

BUG_AUDIT_RX = re.compile(
    r"\b(?:bug|bugs|fix|debug|broken|crash|error|errors|audit|sweep|refactor|test|tests|verify|lint|leak|timeout)\b",
    re.IGNORECASE,
)

DEEP_BUILD_RX = re.compile(
    r"\b(?:build|maximize|optimize|research|best|master|design|engineer|plan|strategy|routine|protocol|system|engine|blueprint|architecture|how\s+to|schedule|workout|armwrestl\w*)\b",
    re.IGNORECASE,
)

TRAINING_RX = re.compile(
    r"\b(?:armwrestl\w*|hook|pronat\w*|supinat\w*|forearm|wrist|grip|gym|workout|lift|strength|hypertrophy|muscle|training|schedule|park|dumbbell)\b",
    re.IGNORECASE,
)


NON_REPO_DOMAIN_RX = re.compile(
    r"\b(?:poco|vermeer|k70|hyperos|tsb|roblox|fps|touch|armwrestl\w*|pronat\w*|forearm|gym|workout|polymarket|gel|lari|visa|ielts)\b",
    re.IGNORECASE,
)
REPO_SIGNAL_RX = re.compile(
    r"\b(?:omega|omega_core|exocortex|adapter|hook|repo|module|py|pytest|unittest|ruff|cli|daemon|handoff|router|gate)\b|\.[a-z]{1,4}\b",
    re.IGNORECASE,
)


def classify_intent(prompt: str) -> str:
    """Classify user prompt into 'bug_audit', 'deep_build', or 'none'."""
    text = (prompt or "").strip()
    words = text.split()
    if len(words) < 3:
        return "none"
    # Do not run repo-wide Python ruff/AST bug_sweep when 'fix' targets phone/TSB/gym/finance!
    if NON_REPO_DOMAIN_RX.search(text) and not REPO_SIGNAL_RX.search(text):
        return "deep_build" if len(words) >= 4 or BUG_AUDIT_RX.search(text) else "none"
    if BUG_AUDIT_RX.search(text):
        return "bug_audit"
    if len(words) >= 4 and DEEP_BUILD_RX.search(text):
        return "deep_build"
    return "none"


def _record_loud_error(
    state_dir: Path,
    *,
    conv_id: str,
    intent: str,
    error_type: str,
    error_msg: str,
) -> dict[str, Any]:
    """Persist fail-loud error record so zero auto-intent failures go unnoticed."""
    state_dir.mkdir(parents=True, exist_ok=True)
    row = {
        "ts": datetime.now(UTC).isoformat(),
        "conv_id": conv_id,
        "intent": intent,
        "error_type": error_type,
        "error": error_msg[:400],
    }
    log_p = state_dir / "auto_intent_errors.jsonl"
    with log_p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def _load_hard_user_constraints(prompt: str) -> str:
    """Collect binding user constraints (athletic profile, pinned constraints, prospective alerts, Obsidian queue)."""
    chunks: list[str] = []

    # 1. Domain-specific athletic profile (prevents Turn-1 violations like 6-day plans, table practice, or diet advice)
    if TRAINING_RX.search(prompt or ""):
        ap = HOME / ".antigem" / "memory" / "global" / "user-athletic-profile.md"
        if ap.is_file():
            raw = ap.read_text(encoding="utf-8", errors="replace")
            body = re.sub(r"^---.*?---\s*", "", raw, count=2, flags=re.DOTALL).strip()
            if body:
                chunks.append("Athletic profile:\n" + body[:550])

    # 2. Pinned global constraints
    pc = HOME / ".antigem" / "memory" / "pinned_constraints.json"
    if pc.is_file():
        try:
            data = json.loads(pc.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                lines = [str((x.get("rule") or x.get("text") or x) if isinstance(x, dict) else x)[:140] for x in data[:6]]
                chunks.append("PINNED CONSTRAINTS:\n" + "\n".join(f"- {ln}" for ln in lines if ln))
        except Exception as _exc:
            _omega_swallow('auto_intent', _exc)

    # 3. Urgent DSH prospective deadlines + Obsidian Action Queue
    try:
        from .dsh_contracts import format_prospective_injection
        pi = format_prospective_injection(window_days=14)
        if pi:
            chunks.append(pi)
    except Exception as _exc:
        _omega_swallow('auto_intent', _exc)
    try:
        from .obsidian import format_action_queue_injection
        oq = format_action_queue_injection()
        if oq:
            chunks.append(oq)
    except Exception as _exc:
        _omega_swallow('auto_intent', _exc)

    if not chunks:
        return ""
    return "<omega_hard_constraints>\n" + "\n\n".join(chunks)[:900] + "\n</omega_hard_constraints>"



_GENERIC_PROMPT_STOPWORDS = frozenset({
    "build", "ultimate", "plan", "from", "all", "existing", "docs", "doc",
    "latest", "research", "best", "master", "design", "engineer", "strategy",
    "routine", "protocol", "system", "engine", "blueprint", "architecture",
    "optimize", "maximize", "create", "make", "full", "complete", "detailed",
    "guide", "help", "with", "that", "this", "your", "into", "about", "using",
    "based", "also", "more", "most", "very", "just", "only", "real", "deep",
    "what", "when", "where", "which", "how", "why", "and", "the", "for", "my",
})


def _extract_domain_tokens(prompt: str) -> list[str]:
    raw = re.findall(r"[a-zA-Z0-9一-鿿Ѐ-ӿ]{3,}", (prompt or "").lower())
    out: list[str] = []
    for tok in raw:
        if tok in _GENERIC_PROMPT_STOPWORDS or tok.isdigit():
            continue
        if tok not in out:
            out.append(tok)
    return out


def _filter_topical_hits(prompt: str, hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop off-topic local FTS5 hits (e.g. unrelated repos matching 1 generic word)."""
    tokens = _extract_domain_tokens(prompt)
    if not tokens:
        return hits
    min_matches = 2 if len(tokens) >= 2 else 1
    kept: list[dict[str, Any]] = []
    for h in hits:
        hay = f"{h.get('title', '')} {h.get('url', '')} {h.get('snippet', '')}".lower()
        matches = 0
        for tok in tokens:
            stem = tok[:6] if len(tok) >= 7 and tok.isascii() else tok
            if stem in hay:
                matches += 1
        if matches >= min_matches:
            kept.append(h)
    return kept


def _run_primary_discovery_bounded(prompt: str, timeout_sec: float = 14.0) -> dict[str, Any]:
    """Local-first FTS5 corpus search (<15ms, $0) with bounded live network fallback (never hangs)."""
    from .v21_brain import _oneshot_discover, audit_primary_research_depth

    local_urls: list[str] = []
    local_snip_parts: list[str] = []
    try:
        from .corpus_store import query_local_corpus
        lc = query_local_corpus(prompt[:140], top_k=12)
        raw_local = lc.get("top_hits") or lc.get("hits") or []
        for h in _filter_topical_hits(prompt, raw_local):
            u = str(h.get("url") or "").strip()
            t = str(h.get("title") or "").strip()
            if u:
                local_urls.append(u)
                local_snip_parts.append(f"{t} {u}")
    except Exception as _exc:
        _omega_swallow('auto_intent', _exc)

    local_snip = "\n".join(local_snip_parts)
    local_gate = audit_primary_research_depth(local_snip)
    if local_gate["passed"]:
        return {
            "ok": True,
            "source": "local_fts5_corpus",
            "primary_count": local_gate["count"],
            "gate_a_passed": True,
            "escalated": False,
            "primary_urls": local_gate["primary_hits"][:5],
            "hit_count": len(local_urls),
        }

    # Live network fallback with generous wall timeout; never discard Turn-1 hits if escalation times out
    def _work() -> dict[str, Any]:
        snip, hits = _oneshot_discover(prompt[:140])
        combined = (local_snip + "\n" + snip).strip()
        gate = audit_primary_research_depth(combined)
        escalated = False
        if not gate["passed"]:
            escalated = True
            esc_snip, _ = _oneshot_discover(f"{prompt[:90]} doi pubmed arxiv rfc quantitative study")
            if esc_snip.strip():
                combined = (combined + "\n" + esc_snip)[:2800]
                gate = audit_primary_research_depth(combined)
        return {
            "ok": True,
            "source": "live_multi_index",
            "primary_count": gate["count"],
            "gate_a_passed": gate["passed"],
            "escalated": escalated,
            "primary_urls": gate["primary_hits"][:5],
            "hit_count": len(hits) + len(local_urls),
        }

    from omega_core.daemon_pool import run_bounded
    try:
        return run_bounded(_work, timeout_sec=timeout_sec)
    except TimeoutError:
        # Graceful degradation if local corpus had any hits; otherwise still surface explicit timeout note
        if local_urls:
            return {
                "ok": True,
                "source": "local_fts5_fallback_after_net_timeout",
                "primary_count": local_gate["count"],
                "gate_a_passed": local_gate["passed"],
                "escalated": True,
                "primary_urls": (local_gate["primary_hits"] or local_urls)[:5],
                "hit_count": len(local_urls),
            }
        raise TimeoutError(f"primary_discovery_exceeded_{timeout_sec}s") from None


def run_auto_intent(
    prompt: str,
    *,
    conv_id: str = "default",
    state_dir: Path | None = None,
    live_network: bool | None = None,
    timeout_sec: float = 14.0,
) -> dict[str, Any]:
    """Automatically execute intent-matched checks; never silently fail."""
    t0 = time.perf_counter()
    sdir = state_dir or (
        Path(os.path.abspath(os.path.expanduser(os.environ["OMEGA_HOME"]))) / "state"
        if os.environ.get("OMEGA_HOME")
        else DEFAULT_STATE_DIR
    )
    intent = classify_intent(prompt)
    if intent == "none":
        return {"ok": True, "intent": "none", "ran": False, "context_block": "", "ms": 0.0}

    use_net = (not bool(os.environ.get("OMEGA_HOME"))) if live_network is None else bool(live_network)

    try:
        if intent == "bug_audit":
            from .bug_sweep import run_bug_sweep

            sweep = run_bug_sweep()
            if sweep["ok"]:
                block = (
                    f'<omega_auto_intent intent="bug_audit" ok="true" files="{sweep["files_scanned"]}">\n'
                    "Auto bug-sweep passed (0 ruff F/E9/B errors, 0 timeout-less subprocess/urlopen, 0 lstrip bugs, 0 unguarded SQLite, 0 broken symlinks). "
                    "Still check edge cases, callers, and state isolation before finishing.\n"
                    "</omega_auto_intent>"
                )
            else:
                err_row = _record_loud_error(
                    sdir,
                    conv_id=conv_id,
                    intent="bug_audit",
                    error_type="bug_sweep_failed",
                    error_msg=json.dumps(sweep, ensure_ascii=False),
                )
                block = (
                    f'<omega_auto_error intent="bug_audit" logged="{sdir / "auto_intent_errors.jsonl"}">\n'
                    f"[OMEGA_AUTO_ERROR] Auto bug-sweep FAILED: {err_row['error']}\n"
                    "Fix every reported defect before replying done.\n"
                    "</omega_auto_error>"
                )
            return {
                "ok": bool(sweep["ok"]),
                "intent": intent,
                "ran": True,
                "data": sweep,
                "context_block": block,
                "ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }

        # intent == "deep_build"
        constraints_block = _load_hard_user_constraints(prompt)
        if use_net:
            disc = _run_primary_discovery_bounded(prompt, timeout_sec=timeout_sec)
            urls_txt = "\n".join(f"- {u}" for u in disc["primary_urls"]) or "- (none returned; run full-page primary search before drafting)"
            block = (
                f'<omega_auto_intent intent="deep_build" source="{disc.get("source", "auto")}" gate_a_passed="{str(disc["gate_a_passed"]).lower()}" primary_count="{disc["primary_count"]}">\n'
                "Auto primary discovery ran before Turn 1:\n"
                f"{urls_txt}\n"
                "Use the primary sources and domain context above directly; keep verification mechanical.\n"
                "</omega_auto_intent>"
            )
            if constraints_block:
                block = constraints_block + "\n" + block
            return {
                "ok": True,
                "intent": intent,
                "ran": True,
                "data": disc,
                "context_block": block,
                "ms": round((time.perf_counter() - t0) * 1000.0, 1),
            }

        block = (
            '<omega_auto_intent intent="deep_build" mode="offline_contract">\n'
            "Apply domain constraints from <omega_hard_constraints> and verify claims with primary sources.\n"
            "</omega_auto_intent>"
        )
        if constraints_block:
            block = constraints_block + "\n" + block
        return {
            "ok": True,
            "intent": intent,
            "ran": True,
            "data": {"offline_contract": True},
            "context_block": block,
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    except Exception as exc:
        err_row = _record_loud_error(
            sdir,
            conv_id=conv_id,
            intent=intent,
            error_type=type(exc).__name__,
            error_msg=str(exc) or repr(exc),
        )
        block = (
            f'<omega_auto_error intent="{intent}" logged="{sdir / "auto_intent_errors.jsonl"}">\n'
            f"[OMEGA_AUTO_ERROR] Auto-intent `{intent}` failed ({err_row['error_type']}): {err_row['error']}\n"
            "Do NOT hide this failure—surface it or recover explicitly.\n"
            "</omega_auto_error>"
        )
        return {
            "ok": False,
            "intent": intent,
            "ran": True,
            "error": err_row,
            "context_block": block,
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
