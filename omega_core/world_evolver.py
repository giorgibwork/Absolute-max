"""WorldEvolver + CounterMem + Novelty Memory ($0 stdlib).

Implements:
- arXiv:2606.30639v2 (WorldEvolver, EMNLP 2026 Findings): frozen-model online
  transition/mismatch rule store with confidence-gated one-step foresight.
- arXiv:2609.31874v1 (CounterMem): verified counterfactual lessons so dead ends
  are remembered as "if X instead of Y -> Z".
- arXiv:2606.01528v1 (Novelty-Signal Memory): scores how novel a transition is
  before compacting it into persistent priors.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

_TOK_RE = re.compile(r"[a-zA-Z0-9_]+")
_DEFAULT_PATH = Path.home() / ".antigem" / "state" / "world_rules.json"


def _toks(text: str) -> set[str]:
    return {t.lower() for t in _TOK_RE.findall(text or "") if len(t) > 1}


def _load(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _save(path: Path, rules: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rules[-200:], indent=2), encoding="utf-8")
    tmp.replace(path)


def record_transition(
    action: str,
    predicted: str,
    actual: str,
    *,
    counterfactual: str = "",
    store_path: Path | None = None,
) -> dict[str, Any]:
    """Store a mismatch-derived rule + optional counterfactual lesson when prediction fails."""
    path = Path(store_path) if store_path else _DEFAULT_PATH
    p_toks = _toks(predicted)
    a_toks = _toks(actual)
    union = p_toks | a_toks
    jaccard = len(p_toks & a_toks) / len(union) if union else 1.0
    mismatch = jaccard < 0.65

    rules = _load(path)
    act_toks = _toks(action)
    max_sim = 0.0
    for r in rules:
        rt = _toks(str(r.get("action") or ""))
        u = act_toks | rt
        if u:
            max_sim = max(max_sim, len(act_toks & rt) / len(u))
    novelty = round(1.0 - max_sim, 4)

    stored = False
    if mismatch or counterfactual.strip():
        rules.append({
            "ts": int(time.time()),
            "action": action.strip()[:240],
            "predicted": predicted.strip()[:240],
            "actual": actual.strip()[:240],
            "counterfactual": counterfactual.strip()[:280],
            "mismatch_score": round(1.0 - jaccard, 4),
            "novelty": novelty,
        })
        _save(path, rules)
        stored = True

    return {
        "ok": True,
        "mismatch": mismatch,
        "mismatch_score": round(1.0 - jaccard, 4),
        "novelty": novelty,
        "stored": stored,
        "rule_count": len(rules),
    }


def predict_and_warn(action: str, *, store_path: Path | None = None, top_k: int = 3) -> dict[str, Any]:
    """Retrieve matching prior mismatch rules & counterfactual warnings before executing."""
    path = Path(store_path) if store_path else _DEFAULT_PATH
    rules = _load(path)
    q = _toks(action)
    scored: list[tuple[float, dict[str, Any]]] = []
    for r in rules:
        rt = _toks(str(r.get("action") or ""))
        if not q or not rt:
            continue
        ov = len(q & rt) / len(q | rt)
        if ov >= 0.2:
            scored.append((ov, r))
    scored.sort(key=lambda x: (-x[0], -float(x[1].get("mismatch_score") or 0.0)))
    matches = [
        {
            "similarity": round(sim, 3),
            "action": r.get("action", ""),
            "actual": r.get("actual", ""),
            "counterfactual": r.get("counterfactual", ""),
            "mismatch_score": r.get("mismatch_score", 0.0),
        }
        for sim, r in scored[: max(1, int(top_k))]
    ]
    return {
        "ok": True,
        "has_warning": bool(matches),
        "warnings": matches,
    }


_EXPERIENCE_PATH = Path.home() / ".antigem" / "state" / "verified_experience.json"


def _load_experiences(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _save_experiences(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(records[-300:], indent=2), encoding="utf-8")
    tmp.replace(path)


def _exp_key(failing_check: dict[str, Any], edit_summary: str) -> str:
    raw = f"{failing_check.get('cmd', '')}\n{failing_check.get('rc', '')}\n{edit_summary.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def record_verified_experience(
    failing_check: dict[str, Any],
    edit_summary: str,
    passing_check: dict[str, Any],
    evaluator_id: str,
    *,
    store_path: Path | None = None,
) -> dict[str, Any]:
    """S-Code Verified Experience (arXiv:2612.07455) gate.

    Accepts ONLY a real fail -> edit -> pass transition where the failing check
    and passing check ran the SAME command, the failing run exited non-zero
    (``rc != 0``), and the passing run exited zero (``rc == 0``). Promotion to
    ``status = "SHARED_SKILL"`` requires at least TWO distinct evaluator IDs.
    """
    f_rc = failing_check.get("rc") if isinstance(failing_check, dict) else None
    p_rc = passing_check.get("rc") if isinstance(passing_check, dict) else None
    f_cmd = failing_check.get("cmd") if isinstance(failing_check, dict) else None
    p_cmd = passing_check.get("cmd") if isinstance(passing_check, dict) else None
    evaluator = str(evaluator_id or "").strip()

    rejection = ""
    if not isinstance(failing_check, dict) or not isinstance(passing_check, dict):
        rejection = "INVALID_CHECK_RECORD"
    elif f_rc is None or p_rc is None:
        rejection = "MISSING_RC"
    elif int(f_rc) == 0:
        rejection = "FAILING_CHECK_PASSED"
    elif int(p_rc) != 0:
        rejection = "PASSING_CHECK_NOT_ZERO"
    elif not f_cmd or not p_cmd or str(f_cmd).strip() != str(p_cmd).strip():
        rejection = "CMD_MISMATCH"
    elif not evaluator:
        rejection = "MISSING_EVALUATOR_ID"

    if rejection:
        return {
            "ok": False,
            "accepted": False,
            "stored": False,
            "status": "REJECTED",
            "error": rejection,
            "evaluators": [],
            "evaluator_count": 0,
        }

    path = Path(store_path) if store_path else _EXPERIENCE_PATH
    records = _load_experiences(path)
    key = _exp_key(failing_check, str(edit_summary or ""))
    record = next((r for r in records if isinstance(r, dict) and r.get("key") == key), None)
    if record is None:
        record = {
            "key": key,
            "ts": int(time.time()),
            "failing_check": {
                "cmd": str(f_cmd),
                "rc": int(f_rc),
            },
            "edit_summary": str(edit_summary or "")[:500],
            "passing_check": {
                "cmd": str(p_cmd),
                "rc": int(p_rc),
            },
            "evaluators": [],
            "status": "VERIFIED_EXPERIENCE",
        }
        records.append(record)

    evaluators = [str(e) for e in (record.get("evaluators") or []) if str(e).strip()]
    if evaluator not in evaluators:
        evaluators.append(evaluator)
    record["evaluators"] = evaluators
    record["updated_ts"] = int(time.time())
    record["status"] = "SHARED_SKILL" if len(set(evaluators)) >= 2 else "VERIFIED_EXPERIENCE"
    _save_experiences(path, records)

    return {
        "ok": True,
        "accepted": True,
        "stored": True,
        "status": record["status"],
        "promoted": record["status"] == "SHARED_SKILL",
        "evaluators": list(evaluators),
        "evaluator_count": len(set(evaluators)),
        "record": dict(record),
        "store_path": str(path),
    }
