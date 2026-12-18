"""OMEGA Dung Abstract Argumentation & MDL/NCD Occam Engine ($0 stdlib).

Two pure-stdlib epistemic engines:
1. Dung's Abstract Argumentation Framework: computes exact Grounded Extension
   fixed-point over claim/counter-claim attack graphs (A attacks B, B attacks C
   => A is mathematically reinstated).
2. Minimum Description Length (MDL) & Normalized Compression Distance (NCD) via
   stdlib lzma: scores competing explanations by compression gain and measures
   structural similarity across unrelated domains.
"""

from __future__ import annotations

import lzma
from collections.abc import Sequence
from typing import Any


def solve_grounded_extension(
    arguments: Sequence[str],
    attacks: Sequence[tuple[str, str]],
) -> dict[str, Any]:
    """Compute Dung's exact Grounded Extension (accepted, defeated, undecided)."""
    args = list(dict.fromkeys(str(a) for a in arguments))
    arg_set = set(args)
    attackers_of: dict[str, set[str]] = {a: set() for a in args}
    for src, dst in attacks:
        s, d = str(src), str(dst)
        if s in arg_set and d in arg_set:
            attackers_of[d].add(s)

    accepted: set[str] = set()
    defeated: set[str] = set()
    while True:
        new_acc = {
            a for a in args
            if a not in accepted and a not in defeated
            and all(att in defeated for att in attackers_of[a])
        }
        if not new_acc:
            break
        accepted |= new_acc
        new_def = {
            a for a in args
            if a not in accepted and a not in defeated
            and any(att in accepted for att in attackers_of[a])
        }
        defeated |= new_def

    undecided = [a for a in args if a not in accepted and a not in defeated]
    return {
        "ok": True,
        "accepted": [a for a in args if a in accepted],
        "defeated": [a for a in args if a in defeated],
        "undecided": undecided,
        "attack_count": sum(len(v) for v in attackers_of.values()),
    }


def _clen(text: str) -> int:
    return len(lzma.compress((text or "").encode("utf-8", errors="replace")))


def ncd_distance(text_a: str, text_b: str) -> float:
    """Normalized Compression Distance in [0, 1+]: lower = higher structural isomorphism."""
    ca = _clen(text_a)
    cb = _clen(text_b)
    cab = _clen((text_a or "") + "\n" + (text_b or ""))
    denom = max(ca, cb, 1)
    return round(max(0.0, (cab - min(ca, cb)) / denom), 4)


def rank_hypotheses_mdl(
    evidence_text: str,
    hypotheses: Sequence[tuple[str, str]],
) -> dict[str, Any]:
    """Rank (name, explanation) hypotheses by MDL: shortest total description + best evidence compression."""
    c_ev = _clen(evidence_text)
    rows: list[dict[str, Any]] = []
    for name, hyp in hypotheses:
        c_h = _clen(hyp)
        c_joint = _clen(hyp + "\n" + evidence_text)
        # Conditional bits to encode evidence given hypothesis: c_joint - c_h
        cond_ev = max(0, c_joint - c_h)
        mdl_total = c_h + cond_ev
        compression_gain = c_ev - cond_ev
        rows.append({
            "name": str(name),
            "mdl_bytes": mdl_total,
            "hypothesis_bytes": c_h,
            "compression_gain_bytes": compression_gain,
            "ncd_to_evidence": ncd_distance(hyp, evidence_text),
        })
    rows.sort(key=lambda r: (r["mdl_bytes"], -r["compression_gain_bytes"]))
    return {
        "ok": True,
        "evidence_bytes": c_ev,
        "best_hypothesis": rows[0]["name"] if rows else "",
        "rankings": rows,
    }
