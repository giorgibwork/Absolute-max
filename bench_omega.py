#!/usr/bin/env python3
"""Reproducible OMEGA micro-benchmark harness for overnight evolution cycles.

Run: python3 bench_omega.py
Prints wall-clock ms for the hot paths touched by the resident daemon + core modules.
No external deps. Deterministic enough for before/after A/B on the same host.
"""
from __future__ import annotations

import os
import statistics
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from omega_core import get_paths
from omega_core.codegraph import CodeGraph
from omega_core.evo import EvolutionLab
from omega_core.forge import SkillForge
from omega_core.memory import KnowledgeFabric
from omega_core.mission import MissionKernel
from omega_core.fabric import IntelligenceFabric


def bench(label: str, fn, n: int = 50) -> float:
    # warmup
    for _ in range(3):
        fn()
    xs = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        xs.append((time.perf_counter() - t) * 1000)
    med = statistics.median(xs)
    print(f"{label}: {med:.3f} ms (median of {n})")
    return med


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        paths = get_paths(omega_home=td)
        for d in ("omega", "state", "vfs"):
            os.makedirs(os.path.join(td, d), exist_ok=True)

        bench("ctor pair (KnowledgeFabric+SkillForge)", lambda: (
            KnowledgeFabric(paths), SkillForge(paths)), 100)

        def codegraph_index():
            cg = CodeGraph(paths)
            cg.index_directory(os.path.dirname(os.path.realpath(__file__)))
        bench("codegraph re-index repo", codegraph_index, 8)

        bench("mission list (ACTIVE)", lambda: MissionKernel(paths).list_missions(state="ACTIVE", limit=10), 30)

        def code_find():
            cg = CodeGraph(paths)
            cg.find_symbol("get_paths", limit=12)
        bench("code find symbol", code_find, 30)

        def compile_context():
            KnowledgeFabric(paths).compile_context(task_family="global", caller_ring=2, budget_chars=2200, telegraphic=True)
        bench("compile context", compile_context, 20)

        bench("fabric host_resources", lambda: IntelligenceFabric(paths).host_resources(), 20)


if __name__ == "__main__":
    main()
