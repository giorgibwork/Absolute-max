"""Repeatable live multi-query quality benchmark (eval) for OMEGA Research."""
from __future__ import annotations

import time
from typing import Any

from .research import SLOP_DOMAINS, extract_anchor_terms

DEFAULT_EVAL_QUERIES: tuple[tuple[str, str], ...] = (
    ("armwrestling_biomechanics", "armwrestling hook pronation tendon stiffness biomechanics hypertrophy"),
    ("android_hyperos_tech", "Redmi K70 HyperOS touch sampling rate latency 2025 2026"),
    ("tendon_physiology", "isometric tendon stiffness collagen synthesis MVC 2025 2026"),
)

_ACADEMIC_REQUIRED_LABELS = frozenset({"armwrestling_biomechanics", "tendon_physiology"})
_BOT_MARKERS = ("javascript is disabled", "verify that you're not a robot", "cookies must be enabled", "client challenge")


def run_research_eval(queries: tuple[tuple[str, str], ...] = DEFAULT_EVAL_QUERIES, *, mode: str = "DEEP") -> dict[str, Any]:
    """Run live unmocked research queries and grade academic yield, topical anchor match, zero bot-wall leakage, and non-slop #1."""
    from .research import ResearchEngine

    t0 = time.monotonic()
    eng = ResearchEngine()
    results: list[dict[str, Any]] = []
    passed = 0

    for label, q in queries:
        qt0 = time.monotonic()
        out = eng.run(q, mode=mode, live_search=True, web_ground=True)
        top_hits = out.get("top_hits") or []
        passages = out.get("top_passages") or []
        academic_cnt = int((out.get("lane_counts") or {}).get("academic") or 0)
        urls_cnt = int(out.get("live_discovered_urls") or len(top_hits))
        bot_leaks = sum(
            1
            for p in passages
            if any(m in str(p.get("passage") or "").lower() for m in _BOT_MARKERS)
        )
        top1_url = str(top_hits[0].get("url") or "").lower() if top_hits else ""
        top1_title = str(top_hits[0].get("title") or "")[:70] if top_hits else ""
        top1_clean = bool(top_hits) and not any(d in top1_url for d in SLOP_DOMAINS)
        anchors = [a.lower() for a in extract_anchor_terms(q, max_terms=4).split() if len(a) >= 3]
        top1_blob = f"{top1_title.lower()} {top1_url}"
        top1_relevant = (not anchors) or any(a in top1_blob for a in anchors)
        acad_ok = (academic_cnt >= 2) if label in _ACADEMIC_REQUIRED_LABELS else True
        ok = (urls_cnt >= 3) and (bot_leaks == 0) and top1_clean and top1_relevant and acad_ok
        if ok:
            passed += 1
        results.append(
            {
                "label": label,
                "ok": ok,
                "ms": round((time.monotonic() - qt0) * 1000.0, 1),
                "urls": urls_cnt,
                "academic_hits": academic_cnt,
                "bot_wall_leaks": bot_leaks,
                "top1_clean": top1_clean,
                "top1_relevant": top1_relevant,
                "top1_title": top1_title,
                "readiness": out.get("readiness"),
                "lane_health": out.get("lane_health"),
            }
        )

    return {
        "ok": passed == len(queries),
        "passed": passed,
        "total": len(queries),
        "total_ms": round((time.monotonic() - t0) * 1000.0, 1),
        "results": results,
    }
