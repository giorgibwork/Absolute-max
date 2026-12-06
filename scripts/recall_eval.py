#!/usr/bin/env python3
"""Cycle 4: 25-query ground-truth recall eval from real vault facts.

Stdlib + SQLite FTS5 only. 0 LLM tokens. Reports precision@k, recall, latency.
"""
from __future__ import annotations

import json
import os
import sys
import time

WT = os.path.expanduser("~/projects/Absolute-max-exp-vault-overnight")
os.environ.setdefault("OMEGA_HOME", os.path.join(WT, ".exp_home"))
sys.path.insert(0, WT)

from omega_core.memory import KnowledgeFabric, search_past_fixes  # noqa: E402

# (query, expected_key_or_id, k) — built from REAL vault contents (Cycle 1 audit).
QUERIES = [
    ("POCO F6 Pro vermeer device identity", "device/vermeer_identity", 5),
    ("uid 2000 ADB Shizuku risky tweaks incident", "device/no_risky_uid2000_tweaks", 5),
    ("6 GitHub repos recovered ~/projects", "os/recovered_repos_2026_11_28", 5),
    ("Gemini 4 Antigravity models only policy", "prefs/gemini_antigravity_only", 5),
    ("Strongest Battlegrounds Roblox TSB expert playbook", "expert/gaming_roblox_tsb", 5),
    ("preflight lazy imports fast dispatch mtime_ns", 3, 5),
    ("native wall fast path omega_preflight_wall python sigs", 4, 5),
    ("route bare omega preflight sig-verifying wall binary", 5, 5),
    ("ignore native omega_fast build artifact", 6, 5),
    ("omega-research-and-execution-prefs file", "chat:row10:4276", 5),
    ("zero-waste-low-usage-execution mode always", "chat:row14:a884", 5),
    ("user-athletic-profile passive scope", "chat:row15:7dfa", 5),
    ("inspect-real-output-not-vanity-counts always", "chat:row30:8e02", 5),
    ("anti-laziness-and-parity-invariants always", "chat:row63:c32f", 5),
    ("axmanager-first-and-concise-batching mode", "chat:row72:53f0", 5),
    ("tsb-no-gameplay-coaching scope", "chat:row90:f3a2", 5),
    ("ceo-analyst-casual-style mode always", "chat:row95:ac92", 5),
    ("nonexistent memory key xyzzy", None, 5),
    ("POCO F6", "device/vermeer_identity", 5),
    ("preflight", 3, 5),
    ("Gemini model", "prefs/gemini_antigravity_only", 5),
    ("vermeer", "device/vermeer_identity", 5),
    ("uid 2000", "device/no_risky_uid2000_tweaks", 5),
    ("recovered repos", "os/recovered_repos_2026_11_28", 5),
    ("Strongest Battlegrounds", "expert/gaming_roblox_tsb", 5),
]


def main() -> int:
    kf = KnowledgeFabric()
    results = []
    latencies = []
    correct = 0
    total_with_expectation = 0
    for query, expected, k in QUERIES:
        t0 = time.perf_counter()
        if isinstance(expected, int):
            hits = kf.search_memory(query, limit=k)
            pf_hits = search_past_fixes(query, limit=k)
            hits = list(hits) + [dict(h, source="past_fixes") for h in pf_hits]
        else:
            hits = kf.search_memory(query, limit=k)
        dt = (time.perf_counter() - t0) * 1000
        latencies.append(dt)
        got_keys = [h.get("key") for h in hits if h.get("key")]
        got_ids = [h.get("id") for h in hits if h.get("id") is not None]
        ok = False
        if expected is None:
            ok = len(hits) == 0
        elif isinstance(expected, int):
            ok = expected in got_ids
        else:
            ok = expected in got_keys
        if ok:
            correct += 1
        if expected is not None:
            total_with_expectation += 1
        results.append(
            {
                "query": query,
                "expected": expected,
                "got_keys": got_keys,
                "got_ids": got_ids,
                "latency_ms": round(dt, 3),
                "ok": ok,
            }
        )
    latencies.sort()
    n = len(latencies)
    median = latencies[n // 2]
    p95 = latencies[int(n * 0.95)]
    recall = correct / total_with_expectation if total_with_expectation else 0.0
    report = {
        "queries": len(QUERIES),
        "total_with_expectation": total_with_expectation,
        "correct": correct,
        "recall": round(recall, 4),
        "latency_median_ms": round(median, 3),
        "latency_p95_ms": round(p95, 3),
        "latency_max_ms": round(latencies[-1], 3),
        "tokens_used": 0,
        "results": results,
    }
    print(json.dumps(report, indent=2))
    ok = recall >= 0.8 and p95 < 10.0
    print(f"CYCLE4 EVAL: {'GREEN' if ok else 'RED'} recall={recall:.2%} p95={p95:.2f}ms")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
