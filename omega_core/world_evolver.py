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
