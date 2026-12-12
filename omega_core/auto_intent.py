"""Automatic Fail-Loud Intent Executor for OMEGA (agy + OpenCode + CLI).

Detects user intent on Turn 1 without babysitting, runs the matching mechanical
command (`bug_sweep` for code/debug/audit, or bounded primary-source discovery
+ Gate A/B/C contract for build/research/optimize/master in ANY domain), and
NEVER fails silently: every error or timeout is logged to `auto_intent_errors.jsonl`
and surfaced loudly in `<omega_auto_error>`.
"""
from __future__ import annotations

import concurrent.futures
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time
from typing import Any

HOME = Path.home()
DEFAULT_STATE_DIR = HOME / ".antigem" / "state"

BUG_AUDIT_RX = re.compile(
    r"\b(?:bug|bugs|fix|debug|broken|crash|error|errors|audit|sweep|refactor|test|tests|verify|lint|leak|timeout)\b",
    re.IGNORECASE,
)

DEEP_BUILD_RX = re.compile(
    r"\b(?:build|maximize|optimize|research|best|master|design|engineer|plan|strategy|routine|protocol|system|engine|blueprint|architecture|how\s+to)\b",
    re.IGNORECASE,
)


def classify_intent(prompt: str) -> str:
    """Classify user prompt into 'bug_audit', 'deep_build', or 'none'."""
    text = (prompt or "").strip()
    words = text.split()
    if len(words) < 3:
        return "none"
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
        "ts": datetime.now(timezone.utc).isoformat(),
        "conv_id": conv_id,
        "intent": intent,
        "error_type": error_type,
        "error": error_msg[:400],
    }
    log_p = state_dir / "auto_intent_errors.jsonl"
    with log_p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def _run_primary_discovery_bounded(prompt: str, timeout_sec: float = 5.0) -> dict[str, Any]:
    """Run in-process multi-index discovery + Gate A depth check within strict wall timeout."""
    from .v21_brain import _oneshot_discover, audit_primary_research_depth

    def _work() -> dict[str, Any]:
        snip, hits = _oneshot_discover(prompt[:140])
        gate = audit_primary_research_depth(snip)
        escalated = False
        if not gate["passed"]:
            escalated = True
            esc_snip, _ = _oneshot_discover(f"{prompt[:90]} doi pubmed arxiv rfc quantitative study")
            if esc_snip.strip():
                snip = (snip + "\n" + esc_snip)[:2400]
                gate = audit_primary_research_depth(snip)
        return {
            "ok": True,
            "primary_count": gate["count"],
            "gate_a_passed": gate["passed"],
            "escalated": escalated,
            "primary_urls": gate["primary_hits"][:5],
            "hit_count": len(hits),
        }

    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(_work)
    try:
        return fut.result(timeout=timeout_sec)
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


def run_auto_intent(
    prompt: str,
    *,
    conv_id: str = "default",
    state_dir: Path | None = None,
    live_network: bool | None = None,
    timeout_sec: float = 5.0,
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
                    "Auto bug-sweep passed (0 ruff F/E9/B errors, 0 timeout-less subprocess/urlopen, 0 lstrip bugs, 0 broken symlinks). "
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
        if use_net:
            disc = _run_primary_discovery_bounded(prompt, timeout_sec=timeout_sec)
            urls_txt = "\n".join(f"- {u}" for u in disc["primary_urls"]) or "- (none returned; run full-page primary search before drafting)"
            block = (
                f'<omega_auto_intent intent="deep_build" gate_a_passed="{str(disc["gate_a_passed"]).lower()}" primary_count="{disc["primary_count"]}">\n'
                "Auto primary discovery ran before Turn 1:\n"
                f"{urls_txt}\n"
                "MANDATORY: Run silent 3-question Frame-Destruction (Frame-Kill, Depth-Floor, Hostile-User Pushback), "
                "engineer a ground-up custom engine with raw low-level primitives (Gate B + Gate C), and do NOT patch generic templates.\n"
                "</omega_auto_intent>"
            )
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
            "MANDATORY: Run `omega v21 oneshot` / primary-source full-page reads (Gate A), silent Frame-Destruction, "
            "and ground-up low-level engine synthesis (Gate B + Gate C).\n"
            "</omega_auto_intent>"
        )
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
