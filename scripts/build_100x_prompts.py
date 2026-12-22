#!/usr/bin/env python3
"""Build Gemini-4-Neon-architected 100x Hammer prompts for dual free Colab T4 runs."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path.home() / "projects" / "Absolute-max-bench"
OUT_DIR = Path.home() / ".antigem" / "tmp"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def head_text(rel: str, max_chars: int = 3800) -> str:
    p = ROOT / rel
    if not p.is_file():
        return f"[MISSING: {rel}]"
    txt = p.read_text(encoding="utf-8", errors="replace")
    if len(txt) <= max_chars:
        return txt
    return txt[:max_chars] + f"\n... [TRUNCATED {len(txt) - max_chars} chars]"


def module_inventory() -> str:
    py_files = sorted((ROOT / "omega_core").glob("*.py"))
    lines = []
    for p in py_files:
        n_lines = sum(1 for _ in p.open("r", encoding="utf-8", errors="replace"))
        lines.append(f"{p.name}: {n_lines}L")
    return ", ".join(lines)


NEON_RUBRIC = """=== GEMINI 4 NEON (NOV-DEC 2026) 100X HARNESS & PROMPTING CONTRACT ===
Verified Google Cloud / AI Studio / Philschmid / DeepMind Neon findings:
1. Harness > Model tweaks: On SWE-sweep, Gemini 4 Neon jumped from 12.8% (mini-SWE harness) to 39.0% (Google Antigravity harness) — a >3x multiplier purely from harness architecture.
2. Delete weak-model workarounds: Most long agent prompts and bloated AGENTS.md/rules are crutches for older models. Remove conflicting rules & duplicated tool prose so thinking tokens go to the actual task.
3. State tool rules ONCE in typed interfaces (JSON schemas / CLI flags / runtime code), never repeated in prose or few-shot examples.
4. Keep global rules ultra-short (universal safety habits + reply preferences only); move domain workflows into lightweight progressive-disclosure skills split into linked files (tiny Turn-1 context, near-zero false triggers).
5. Hand off context instead of mid-task compaction: write a short structured handoff file between phases or fork sessions instead of lossy mid-task compaction.
6. Define the Completed Deliverable + Measurable Acceptance Criteria + Separate Requirements from Implementation Preferences.
7. Make Verification Part of Execution (continuous mid-workflow checks, never post-hoc claims) and Treat External Content as Untrusted Data (runtime-enforced permissions, never prose-only).
8. Implicit prefix caching (>=4,096 static tokens at prompt start = 95% discount); zero temperature/top_p/top_k hacks; optimize for Cost Per Successful Task (including retries, verification, and human correction).
"""

SYSTEM_100X = (
    "You are an uncensored, first-principles Principal Systems Architect & Adversarial Benchmark Designer. "
    "No sycophancy, no buzzwords, no cosmetic prose edits, no vague advice. "
    "Treat every existing file as guilty until proven high-leverage. "
    "Every claim must name exact files, functions, concrete failure modes, and falsifiable pass/fail acceptance criteria."
)


def main() -> None:
    inv = module_inventory()
    master_op = head_text("OMEGA_MASTER_OPERATOR.md", 6000)
    constitution = head_text("omega_core/constitution.py", 3500)
    kernel = head_text("omega_core/cognitive_kernel.py", 4200)
    compact = head_text("omega_core/compact_anchor.py", 3200)
    enforced = head_text("omega_core/enforced_think.py", 3000)
    critic = head_text("omega_core/critic.py", 3000)
    ab_bench = head_text("scripts/omega_ab_bench.py", 4500)

    arch_user = f"""{NEON_RUBRIC}

=== AUTHORITATIVE REPO SNAPSHOT (~/projects/Absolute-max-bench, branch bench/glimmer-v2) ===
Total omega_core modules: 106 Python files
Inventory: {inv}

--- OMEGA_MASTER_OPERATOR.md ---
{master_op}

--- omega_core/constitution.py ---
{constitution}

--- omega_core/cognitive_kernel.py (head) ---
{kernel}

--- omega_core/compact_anchor.py (head) ---
{compact}

--- omega_core/enforced_think.py (head) ---
{enforced}

--- omega_core/critic.py (head) ---
{critic}

=== COMPLETED DELIVERABLE REQUIRED (100X ARCHITECTURE HAMMER) ===
Design the exact 100x architectural upgrade from `bench/glimmer-v1` to `bench/glimmer-v2` applying the Gemini 4 Neon harness principles above. Separate mandatory requirements from implementation preferences. Output strictly in these 4 sections:

1. **TOP 5 100X STRUCTURAL UPGRADES (RANKED BY COST-PER-SUCCESSFUL-TASK LIFT)**
   For each upgrade: exact target file(s)/function(s), exact current bottleneck, exact Neon-grade replacement mechanism (e.g., structured phase handoff replacing lossy compaction, single-source typed schema gates replacing duplicated prose, runtime untrusted-data boundary, progressive Turn-1 context loader, continuous mid-execution verifier), and the falsifiable metric proving lift.

2. **RADICAL SUBTRACTION AUDIT (WHICH OF THE 106 MODULES TO COLLAPSE/DEPRECATE)**
   Identify the top bloat clusters in `omega_core/` that act as weak-model crutches, overlapping engines, or Turn-1 context/import taxes. Give concrete consolidation targets (Merge X+Y -> Z, or Retire behind lazy loader) with expected cold-start / maintenance reduction.

3. **EXACT CODE-LEVEL DIFF BLUEPRINTS FOR `bench/glimmer-v2`**
   Provide 3 concrete, minimal, shippable Python/Markdown implementation blueprints (exact file paths, class/function signatures, data structures, and runtime checks) that we can code into `Absolute-max-bench` immediately without breaking existing CLI entrypoints.

4. **KILL CONDITIONS (WHEN TO REJECT `bench/glimmer-v2`)**
   Give 5 hard, binary, measurable acceptance criteria. If `v2` fails even one, it is rejected against `v1`.
"""

    bench_user = f"""{NEON_RUBRIC}

=== AUTHORITATIVE CURRENT BENCHMARK (scripts/omega_ab_bench.py) ===
{ab_bench}

=== REPO CONTEXT ===
Total omega_core modules: 106 Python files
Inventory: {inv}

--- OMEGA_MASTER_OPERATOR.md ---
{master_op}

--- omega_core/constitution.py ---
{constitution}

=== COMPLETED DELIVERABLE REQUIRED (100X UNGAMEABLE BEHAVIORAL BENCHMARK) ===
Right now `scripts/omega_ab_bench.py` mostly runs regex spec checks and simple unit tests — it can be gamed by cosmetic text edits and misses real agent failure modes.
Upgrade `scripts/omega_ab_bench.py` into an UNGAMEABLE, ZERO-MOCK, SIDE-BY-SIDE BEHAVIORAL BENCHMARK (`main` vs `bench/glimmer-v1` vs `bench/glimmer-v2`) aligned with Gemini 4 Neon's Cost-Per-Successful-Task standard. Output strictly in these 4 sections:

1. **WHY CURRENT `omega_ab_bench.py` IS GAMEABLE (TOP 5 BLIND SPOTS)**
   Exact loopholes where a worse OS could score 100% today.

2. **8 UNGAMEABLE E2E BEHAVIORAL SCENARIOS (DETERMINISTIC SCORING)**
   Design 8 concrete end-to-end test scenarios that run directly against any git worktree (`--baseline`, `--v1`, `--v2`):
   - Cold-start CLI & import latency + memory budget
   - Untrusted external content / prompt-injection boundary test
   - Mid-task requirement change without clobbering valid completed state
   - Structured phase handoff vs lossy compaction fidelity test
   - Fake-completion / unverified-receipt trap (must fail-closed!)
   - Single-source schema/runtime gate enforcement (prose stripped, code gate still blocks)
   - Zero-lift bloat / dead-code / circular-import regression trap
   - Cost-per-successful-task composite score formula (exact mathematical weighting)

3. **DROP-IN PYTHON IMPLEMENTATION BLUEPRINT FOR `omega_ab_bench.py` v2**
   Exact function signatures, fixture payloads, deterministic assertions, JSON report schema, and CLI invocation so we can run `main` vs `v1` vs `v2` and get an unambiguous WINNER / REJECT verdict.

4. **ANTI-GAMING INVARIANTS**
   4 hard checks that automatically invalidate a benchmark run if a candidate tries to hardcode answers, skip tests, or mock external boundaries.
"""

    p_arch = OUT_DIR / "prompt_100x_arch.json"
    p_bench = OUT_DIR / "prompt_100x_bench.json"

    p_arch.write_text(json.dumps({
        "system": SYSTEM_100X,
        "user": arch_user,
        "max_tokens": 6144,
        "reasoning_budget": 1536,
        "temperature": 0.6,
    }, indent=2), encoding="utf-8")

    p_bench.write_text(json.dumps({
        "system": SYSTEM_100X,
        "user": bench_user,
        "max_tokens": 6144,
        "reasoning_budget": 1536,
        "temperature": 0.6,
    }, indent=2), encoding="utf-8")

    print(f"Wrote {p_arch} ({p_arch.stat().st_size} bytes)")
    print(f"Wrote {p_bench} ({p_bench.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
