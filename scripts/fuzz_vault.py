#!/usr/bin/env python3
"""Cycle 4: corrupt-input fuzzing for search_memory / search_past_fixes / add_memory.

Stdlib only. 0 LLM tokens. Asserts zero exceptions on hostile/malformed input.
"""
from __future__ import annotations

import os
import sys
import time

WT = os.path.expanduser("~/projects/Absolute-max-exp-vault-overnight")
os.environ.setdefault("OMEGA_HOME", os.path.join(WT, ".exp_home"))
sys.path.insert(0, WT)

from omega_core.memory import KnowledgeFabric, add_past_fix, search_past_fixes  # noqa: E402

kf = KnowledgeFabric()
exceptions = 0
total = 0

fuzz_inputs = [
    "", "   ", None, "AND OR NEAR", '"unclosed quote', "OR OR OR",
    "AND AND AND", "NOT", ":" * 5000, "'; DROP TABLE memories; --",
    "memories_fts MATCH '", "\x00nullbyte", "preflight" * 200,
    "(", ")", "[", "]", "{", "}", "<", ">", "\\", "|", "^", "~", "+", "-", "*", "/",
    "vermeer\\ndevice\\nidentity", "\t\n\r", "日本語テスト", "поиск",
    "emoji \U0001F600\U0001F680 test", "%" * 1000, "_" * 1000, "A" * 100000,
]

t0 = time.perf_counter()
for q in fuzz_inputs:
    total += 1
    try:
        kf.search_memory(q if q is not None else "", limit=5)
    except Exception as e:  # noqa: BLE001
        exceptions += 1
        print(f"EXCEPTION search_memory({q!r}): {type(e).__name__}: {e}")

weird_writes = [
    ("k", "\x00\x01\x02"),
    ("k" * 5000, "text"),
    ("k", "text" * 5000),
    ("key with 'quotes' and \"dquotes\"", "text"),
    ("../escape", "traversal"),
]
for key, text in weird_writes:
    total += 1
    try:
        add_past_fix(key, text, "fix", verification_cmd="", provenance_uri="local://fuzz")
    except Exception as e:  # noqa: BLE001
        exceptions += 1
        print(f"EXCEPTION add_past_fix({key!r}, ...): {type(e).__name__}: {e}")

for q in [None, "", '"unclosed', "OR OR", ":" * 5000, "\x00"]:
    total += 1
    try:
        search_past_fixes(q if q is not None else "", limit=5)
    except Exception as e:  # noqa: BLE001
        exceptions += 1
        print(f"EXCEPTION search_past_fixes({q!r}): {type(e).__name__}: {e}")

dt = (time.perf_counter() - t0) * 1000
print(f"FUZZ: total={total} exceptions={exceptions} elapsed={dt:.0f}ms")
print("FUZZ:", "GREEN" if exceptions == 0 else "RED")
raise SystemExit(0 if exceptions == 0 else 1)
