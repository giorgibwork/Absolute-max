"""One shared fail-closed reasoning gate for every harness.

Combines OpenCode enforcement, Gemini cognitive veto, and hard constraints.
"""
from __future__ import annotations

import re
from typing import Any

from . import OmegaPaths
from .cognitive_kernel import audit_non_pessimism, audit_stop_cognition, load_cognitive_state
from .constitution import load
from .errors import swallow as _omega_swallow
from .opencode_enforce import enforce

MISSING_PROOF_RX = re.compile(
    r"\b(?:everything is fixed|all tests pass|fully verified|done and perfect)\b", re.IGNORECASE)


def audit(conv_id: str, request: str, draft: str, *, code_edited: bool = False,
          paths: OmegaPaths | None = None) -> dict[str, Any]:
    defects: list[dict[str, str]] = []
    cid = conv_id or "default"
    open_walls = 0
    rungs_n = 0
    try:
        st = load_cognitive_state(cid, paths)
        open_walls = sum(1 for w in (st.get("wall_events") or []) if not w.get("resolved"))
        rungs_n = len(st.get("bypass_rungs") or [])
    except Exception as _exc:
        _omega_swallow("reasoning_gate_state", _exc, hot=True)
        open_walls = 0
        rungs_n = 0
    cg_capped = False
    try:
        cg = audit_stop_cognition(cid, request or "", draft or "",
                                  code_edited=code_edited, paths=paths)
        cg_capped = bool(cg.get("capped"))
        if cg.get("block"):
            defects.append({"source": "cognitive_kernel", "code": "cognitive_veto", "detail": str(cg.get("reason", ""))})
    except Exception as exc:
        defects.append({"source": "reasoning_gate", "code": "cognitive_error", "detail": type(exc).__name__})
    try:
        oc = enforce(request or "", draft or "", open_walls=open_walls, bypass_rungs_tried=rungs_n)
        for d in (oc.get("defects") or []):
            # Respect cognitive stop-veto cap so Stop hooks never enter an infinite retry loop
            if cg_capped and (
                d.get("code") == "PREMATURE_SURRENDER"
                or "premature_surrender" in str(d.get("detail", ""))
            ):
                continue
            defects.append({"source": "opencode_enforce", "code": d.get("code", ""), "detail": d.get("detail", "")})
    except Exception as exc:
        defects.append({"source": "reasoning_gate", "code": "enforce_error", "detail": type(exc).__name__})
    # Hard constraint: non-pessimistic default — veto false-ceiling acceptance without sanctioned escalation proof.
    if not cg_capped:
        try:
            np_res = audit_non_pessimism(draft or "", open_walls=open_walls, bypass_rungs_tried=rungs_n)
            if np_res.get("verdict") == "REVISE" and not any(
                "PREMATURE_SURRENDER" in str(d.get("detail", "")) or d.get("code") == "PREMATURE_SURRENDER"
                for d in defects
            ):
                defects.append({
                    "source": "non_pessimism",
                    "code": "PREMATURE_SURRENDER",
                    "detail": f"Pessimistic false-ceiling claim ({', '.join(np_res.get('pessimistic_hits') or [])[:120]})",
                })
        except Exception as exc:
            defects.append({"source": "reasoning_gate", "code": "non_pessimism_error", "detail": type(exc).__name__})
    # Hard constraint: no victory claim without a measured locator.
    if MISSING_PROOF_RX.search(draft or "") and not re.search(r"\d+/\d+|\b\d+(?:\.\d+)?\s*(?:ms|s|%)|file://", draft or ""):
        defects.append({"source": "constitution", "code": "victory_without_evidence", "detail": "Measured proof required"})
    return {
        "block": bool(defects),
        "reason": "; ".join(d.get("code", "") for d in defects)[:220],
        "defects": defects[:6],
        "pins": len(load(paths)),
        "source": "unified_reasoning_gate",
    }
