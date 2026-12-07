"""One shared fail-closed reasoning gate for every harness.

Combines OpenCode enforcement, Gemini cognitive veto, and hard constraints.
"""
from __future__ import annotations

import re
from typing import Any

from . import OmegaPaths
from .cognitive_kernel import audit_stop_cognition
from .constitution import load
from .opencode_enforce import enforce

MISSING_PROOF_RX = re.compile(
    r"\b(?:everything is fixed|all tests pass|fully verified|done and perfect)\b", re.IGNORECASE)


def audit(conv_id: str, request: str, draft: str, *, code_edited: bool = False,
          paths: OmegaPaths | None = None) -> dict[str, Any]:
    defects: list[dict[str, str]] = []
    try:
        oc = enforce(request or "", draft or "")
        for d in (oc.get("defects") or []):
            defects.append({"source": "opencode_enforce", "code": d.get("code", ""), "detail": d.get("detail", "")})
    except Exception as exc:
        defects.append({"source": "reasoning_gate", "code": "enforce_error", "detail": type(exc).__name__})
    try:
        cg = audit_stop_cognition(conv_id or "default", request or "", draft or "",
                                  code_edited=code_edited, paths=paths)
        if cg.get("block"):
            defects.append({"source": "cognitive_kernel", "code": "cognitive_veto", "detail": str(cg.get("reason", ""))})
    except Exception as exc:
        defects.append({"source": "reasoning_gate", "code": "cognitive_error", "detail": type(exc).__name__})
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
