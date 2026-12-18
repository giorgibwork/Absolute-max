"""ACE Prerequisite Tool-Chain Cache + ODAR Varentropy Router + CodeEvolve Islands ($0 stdlib).

Implements:
- arXiv:2607.15593v1 & arXiv:2601.08276v2: co-occurrence prerequisite tool-chain
  caching so invoking tool A pre-recommends likely follow-up tools B/C.
- arXiv:2602.23681 (ODAR): varentropy-triggered routing across local / Helium / Neon.
- arXiv:2510.14150v6 (CodeEvolve): diversity-preserving islands tournament selection.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any
from collections.abc import Sequence

_DEFAULT_CACHE = Path.home() / ".antigem" / "state" / "tool_chains.json"


def _load_chains(path: Path) -> dict[str, dict[str, int]]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _save_chains(path: Path, data: dict[str, dict[str, int]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def record_tool_chain(sequence: Sequence[str], *, cache_path: Path | None = None) -> dict[str, Any]:
    """Update bigram co-occurrence counts from an executed tool sequence."""
    tools = [str(t).strip() for t in sequence if str(t).strip()]
    if len(tools) < 2:
        return {"ok": False, "error": "need_at_least_two_tools"}
    path = Path(cache_path) if cache_path else _DEFAULT_CACHE
    data = _load_chains(path)
    edges = 0
    for a, b in zip(tools, tools[1:]):
        bucket = data.setdefault(a, {})
        bucket[b] = int(bucket.get(b, 0)) + 1
        edges += 1
    _save_chains(path, data)
    return {"ok": True, "edges_recorded": edges, "source_tools": len(data)}


def recommend_next_tools(current_tool: str, *, cache_path: Path | None = None, top_k: int = 3) -> dict[str, Any]:
    """Recommend prerequisite/follow-up tools for pre-loading schemas."""
    path = Path(cache_path) if cache_path else _DEFAULT_CACHE
    bucket = _load_chains(path).get(str(current_tool).strip(), {})
    total = sum(int(v) for v in bucket.values())
    if total == 0:
        return {"ok": True, "current_tool": current_tool, "recommendations": []}
    ranked = sorted(bucket.items(), key=lambda kv: -int(kv[1]))[: max(1, int(top_k))]
    return {
        "ok": True,
        "current_tool": current_tool,
        "recommendations": [
            {"tool": name, "count": int(cnt), "prob": round(int(cnt) / total, 4)}
            for name, cnt in ranked
        ],
    }


def varentropy_route(candidate_probs: Sequence[float]) -> dict[str, Any]:
    """ODAR epistemic-uncertainty router across local_omega_llm / gemini-helium / gemini-4-neon-high."""
    raw = [max(1e-9, float(p)) for p in candidate_probs]
    if not raw:
        return {"ok": False, "error": "empty_probs"}
    s = sum(raw)
    ps = [p / s for p in raw]
    logps = [-math.log2(p) for p in ps]
    entropy = sum(p * lp for p, lp in zip(ps, logps))
    varentropy = sum(p * ((lp - entropy) ** 2) for p, lp in zip(ps, logps))

    if entropy < 0.45 or (entropy < 0.65 and varentropy < 1.2):
        tier = "local_omega_llm"
    elif entropy < 1.30 and varentropy < 1.8:
        tier = "gemini-helium"
    else:
        tier = "gemini-4-neon-high"

    return {
        "ok": True,
        "entropy_bits": round(entropy, 4),
        "varentropy": round(varentropy, 4),
        "selected_model": tier,
    }


def islands_select(
    population: Sequence[dict[str, Any]],
    *,
    n_islands: int = 3,
    per_island: int = 2,
) -> dict[str, Any]:
    """CodeEvolve islands-based selection preserving diversity across distinct niches."""
    if not population:
        return {"ok": False, "error": "empty_population"}
    k = max(1, int(n_islands))
    m = max(1, int(per_island))
    islands: dict[int, list[dict[str, Any]]] = {i: [] for i in range(k)}
    for idx, item in enumerate(population):
        isl = int(item.get("island", idx % k)) % k
        islands[isl].append(dict(item))
    selected: list[dict[str, Any]] = []
    for isl in range(k):
        ranked = sorted(islands[isl], key=lambda x: -float(x.get("fitness", 0.0)))
        selected.extend(ranked[:m])
    return {
        "ok": True,
        "n_islands": k,
        "selected": selected,
        "selected_count": len(selected),
    }
