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


class WideReadPool:
    """SWAN (arXiv:2612.00940) speculative wide-read cache with provable containment.

    ``put_wide`` caches a span wider than the lines actually read (e.g.
    ``start-60..end+60``); ``get_contained`` serves an exact narrow slice
    ONLY when a cached wider span fully contains the request, else ``None``.
    Line numbers follow the caller's convention: line index 0 is the cached
    span's ``start_line`` and the slice length is ``end-start+1``.
    """

    def __init__(self, max_entries: int = 32) -> None:
        self.max_entries = max(1, int(max_entries))
        self._spans: dict[str, dict[str, Any]] = {}

    def put_wide(
        self,
        path: str,
        start_line: int,
        end_line: int,
        lines: Sequence[str] | str,
    ) -> dict[str, Any]:
        key = str(path)
        start = int(start_line)
        end = int(end_line)
        if end < start:
            start, end = end, start
        span_lines = lines.splitlines() if isinstance(lines, str) else [str(ln) for ln in lines]
        self._spans.pop(key, None)
        self._spans[key] = {"start_line": start, "end_line": end, "lines": span_lines}
        while len(self._spans) > self.max_entries:
            oldest = next(iter(self._spans))
            del self._spans[oldest]
        return {
            "ok": True, "path": key, "wide_span": (start, end),
            "start_line": start, "end_line": end, "line_count": len(span_lines),
            "entries": len(self._spans),
        }

    def get_contained(self, path: str, start_line: int, end_line: int) -> dict[str, Any] | None:
        """Return the exact narrow slice iff a cached span fully contains it."""
        entry = self._spans.get(str(path))
        if entry is None:
            return None
        req_start, req_end = int(start_line), int(end_line)
        if req_end < req_start:
            req_start, req_end = req_end, req_start
        span_start, span_end = int(entry["start_line"]), int(entry["end_line"])
        if req_start < span_start or req_end > span_end:
            return None
        all_lines: list[str] = entry["lines"]
        offset = req_start - span_start
        width = req_end - req_start + 1
        narrow = list(all_lines[offset:offset + width])
        if len(narrow) != width or offset < 0 or offset + width > len(all_lines):
            return None
        # LRU touch.
        self._spans.pop(str(path), None)
        self._spans[str(path)] = entry
        return {
            "hit": True,
            "path": str(path),
            "start_line": req_start,
            "end_line": req_end,
            "wide_span": (span_start, span_end),
            "lines": narrow,
            "text": "\n".join(narrow),
        }

    def prefetch_hint(
        self,
        current_tool: str,
        current_path: str,
        *,
        start_line: int | None = None,
        end_line: int | None = None,
        cache_path: Path | None = None,
        top_k: int = 3,
    ) -> dict[str, Any]:
        """Bigram recommendations + a wide (±60) line-window prefetch bound."""
        rec = recommend_next_tools(str(current_tool), cache_path=cache_path, top_k=top_k)
        recommendations = list(rec.get("recommendations") or [])
        lo = int(start_line) if start_line is not None else 1
        hi = int(end_line) if end_line is not None else lo
        wide_start = max(1, lo - 60)
        wide_end = hi + 60
        return {
            "ok": True,
            "current_tool": str(current_tool),
            "current_path": str(current_path),
            "recommendations": recommendations,
            "recommended_tools": [str(r.get("tool")) for r in recommendations if r.get("tool")],
            "wide_window": {
                "path": str(current_path),
                "start_line": wide_start,
                "end_line": wide_end,
            },
            "wide_span_hint": (wide_start, wide_end),
            "cached_hit": self.get_contained(str(current_path), lo, hi) is not None,
        }


def prefetch_hint(
    current_tool: str,
    current_path: str,
    *,
    start_line: int | None = None,
    end_line: int | None = None,
    cache_path: Path | None = None,
    top_k: int = 3,
    pool: WideReadPool | None = None,
) -> dict[str, Any]:
    """Module-level SWAN hint: bigram next-tools + wide line-window bounds."""
    return (pool or WideReadPool()).prefetch_hint(
        current_tool, current_path,
        start_line=start_line, end_line=end_line,
        cache_path=cache_path, top_k=top_k,
    )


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
