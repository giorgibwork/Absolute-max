# OMEGA APEX / ABSOLUTE MAX — Master Architecture & Recursive Maximization Plan

**Baseline Snapshot:** `backup/pre-apex-maximization` (`HEAD` @ `ec2ab6b`)  
**Verification Authority:** `omega e2e` + `omega_core.apex_benchmarks` (Benchmarks A–E with locked unseen holdouts & causal ablation)  
**Hard Code Boundaries:** `$0.00` incremental spend by default · `2,000 GEL` ring-fenced principal floor · `$TMPDIR`/`~` Android-safe paths · reversible worktree/branch rollback · zero remote pushes without explicit operator approval.

---

## 1. Ground-Truth Audit of `v0` (Why Incumbent `Absolute-max` Fell Short)

Running the live repository cold—treating every past claim in `mmharness.md` and `ledger/STATUS.md` as `UNVERIFIED`—exposed six root structural defects:

1. **False-Green Benchmarks Masking Broken Live Paths:** `scripts/omega_ab_bench.py` scored `100.0 (10/10)` and `intelligence_scoreboard.py` scored `3/3` **at the exact same moment** `omega e2e` failed `9/17` live checks (`E2E_EXIT=1`).
2. **Hardcoded Repo Paths & Silent Worktree Cross-Contamination:** All six `adapters/antigem/*.py` hooks, `omega_core/self_heal.py`, `omega_core/jury.py`, and `native/Makefile` hardcoded `~/projects/Absolute-max`. Whenever run inside an isolated `git worktree` (`outer_loop.py`), a remote worker, or a non-hardcoded directory, hooks either crashed with `ModuleNotFoundError: No module named 'omega_core'` or **silently imported the old main repo instead of the candidate worktree under test**.
3. **Cold-Start Unhydrated State & Fragile Transport:** `omega_astra_bundle.tar.gz` sat unused on cold boot; native C fast-path hooks and Rust `omega-daemon` (`:4444`) were unbuilt/down; `_scrapling_get` returned dead `status=0` when optional C wheels were absent instead of escalating cleanly through browser-header TLS transports; `wiring_audit.py` failed on external host paths outside repo control.
4. **Missing Universal 7-Level Recursive Maximization Engine (`mmharness.md` §1–§3):**
   - `router.py` only emitted static regex prompt hints (`[Omega->DEEP]`).
   - `auto_intent.py` bucketed requests into two coarse regex bins (`bug_audit` / `deep_build`).
   - `MissionKernel.compile_intent` literally executed `obj = (objective or req).strip()`—zero intent reconstruction, zero premise challenge, zero objective upgrading, zero solution-space expansion.
   - Result: Giorgi remained the external quality-control and maximization loop.
5. **Shallow Keyword Anticipation Instead of Intellectual Initiative (`mmharness.md` §3 & Turns 589–914):** `pushback_anticipator.py` checked 18 static banned-term regexes (EZ-bar, Game Turbo, `/tmp`, 2,000 GEL) while missing the 10 recurring intellectual defects Giorgi repeatedly had to correct:
   - Arbitrary top-3 truncation ("Why 3 and not all the high-leverage ones?")
   - Premature soft-wall surrender after one local failure
   - Silent `--fast` / snippet-only research downgrades
   - Confusing module existence/unit counts with causal downstream decision lift
   - Editing `.md` prose and claiming behavioral fixes without code gates
   - Polishing 1 option instead of expanding orthogonal mechanisms (`Eliminate`, `Invert`, `Transfer`, `Synthesize`)
   - Returning unranked possibilities or "what you could do" instead of ranked decisions with falsifiers
   - Fixing a bug without diagnosing *why OMEGA failed to anticipate or detect it*
   - Counting syndicated copies of one claim as independent confirmations
   - Assuming runtime/provider availability without probing live capabilities
6. **Intelligence-Blind Self-Improvement Loop (`outer_loop.py`):** `outer_loop.py` defined fitness as `40 (held-out unit tests) + 40 (0 ruff errors) + 20 (fast import_ms)`. It was 100% blind to intent recovery, anticipated corrections, research depth, causal lift, and Goodhart overfitting.

---

## 2. Target Architecture — One Self-Maximizing Personal Intelligence OS

```text
           1 Imperfect User Sentence (Phone / AntiGem / CLI / MCP)
                                     │
                 ┌───────────────────▼───────────────────┐
                 │  1. Universal Maximization Engine     │
                 │     (omega_core/maximizer.py)         │
                 │  • Instinctive Intent & Context Fuse  │
                 │  • Premise Challenger & Ceiling Reset │
                 │  • Immutable original_request +       │
                 │    Upgraded Objective & Frozen Judge  │
                 │  • Adaptive Minimal Prompt Compiler   │
                 └───────────────────┬───────────────────┘
                                     │
                 ┌───────────────────▼───────────────────┐
                 │  2. 4-Investigation Expansion &       │
                 │     Research Institution              │
                 │  • Solve / Outthink / Outgrow /       │
                 │    Outperform                         │
                 │  • Research-the-Research VoI Planner  │
                 │  • Cross-Lingual EN/ZH/RU/JA Queries  │
                 │  • Independent Evidence-Lineage Dedup │
                 │  • Structure-Aware TOC/Trie Retrieval │
                 └───────────────────┬───────────────────┘
                                     │
                 ┌───────────────────▼───────────────────┐
                 │  3. Hard Code Gates & Unified Mission │
                 │  • neon_gate + tx_gate (2,000 GEL,    │
                 │    $0 spend, $TMPDIR, banned items)   │
                 │  • Unified MissionKernel + Handoff    │
                 │    (RECEIVED->UNDERSTOOD->PLANNED->   │
                 │     RUNNING->VERIFYING->VERIFIED)     │
                 │  • Idempotent Ops & Crash Checkpoints │
                 └───────────────────┬───────────────────┘
                                     │
                 ┌───────────────────▼───────────────────┐
                 │  4. Independent Verification &        │
                 │     Recursive Meta-Maximizer          │
                 │  • Anticipated-Correction Gate        │
                 │  • Double-Diagnosis Failure Learning  │
                 │  • 4-Level Causal Capability Registry │
                 │  • omega e2e + Benchmarks A–E         │
                 │  • Intelligence-Driven Outer Loop     │
                 │    with Holdout Goodhart Veto         │
                 └───────────────────────────────────────┘
```

---

## 3. Execution Sequence & Proof Gates (8 Iterations)

1. **Iteration 0 (Baseline & Blueprint):** Lock `backup/pre-apex-maximization` rollback ref, measure unvarnished live baseline (`omega e2e` 8/17, `omega_ab_bench` 10/10, `scoreboard` 3/3), author master blueprint.
2. **Iteration 1 (Portable Paths, Cold-Start Bootstrap & `omega e2e` 17/17 Floor):**
   - Replace every hardcoded `~/projects/Absolute-max` in `adapters/antigem/*.py`, `omega_core/self_heal.py`, `omega_core/jury.py`, `exocortex/*.py`, and `native/Makefile` with dynamic `__file__`-derived resolution honoring `OMEGA_REPO`.
   - Build & start Rust `omega-daemon` (`:4444`) and C hooks (`native/`), add idempotent `bootstrap_cold_start()` in `omega_core/self_heal.py` (hydrating memory/constraints/MOSS baseline from `omega_astra_bundle.tar.gz` when missing), harden `_scrapling_get` transport escalation, and align `wiring_audit.py` portable contract checks.
   - **Gate:** `omega e2e` reaches `17/17 PASS` (`rc=0`), and a deliberate rule-flip inside an isolated copy forces `omega e2e` RED (`rc!=0`).
3. **Iteration 2 (Build Locked Judges — Benchmarks A–E in `omega_core/apex_benchmarks.py`):**
   - **Benchmark A (Anticipated Correction Replay):** 24 real historical cases (14 dev + 10 locked holdout) across personal boundaries and all 10 intellectual failure modes, plus benign/terse false-positive traps.
   - **Benchmark B (1 Imperfect Sentence vs. Manual Expert Prompting):** 4-way paired comparison (`Bare`, `Manual Expert Prompt`, `Incumbent OMEGA`, `Maximized OMEGA`) across 8 multi-domain tasks (research repair, Vermeer touch latency, 2,500 GEL bounded opportunity, armwrestling biomechanics, crash-safe SQLite state, syndicated myth busting, soft-wall tool failure, multi-file refactor).
   - **Benchmark C (Discovery & Structure-Aware Retrieval):** Syndicated 10-clone echo-chamber rejection + hierarchical TOC/trie section retrieval vs. flat length chunking.
   - **Benchmark D (Missing-Capability Synthesis):** End-to-end recognition of an absent capability, deterministic tool synthesis, isolated verification, and reuse.
   - **Benchmark E (Causal Ablation & Anti-Goodhart Gate):** Component-by-component ablation proving positive causal lift for every active subsystem and flagging any `<= 0` lift component for pruning.
   - **Gate:** Record incumbent `v1` baseline scores honestly before upgrading intelligence.
4. **Iteration 3 (Universal 7-Level Recursive Maximization Engine — `omega_core/maximizer.py`):**
   - Implement `maximize_request()` + Adaptive Minimal Prompt Compiler + 4-Investigation (`Solve`, `Outthink`, `Outgrow`, `Outperform`) generator + unified `MissionKernel` lifecycle integration + CLI `omega maximize "<messy sentence>"` + automatic Turn-1 `router.py` / `auto_intent.py` wiring.
   - **Gate:** Strictly beat both `Incumbent OMEGA` and `Manual Expert Prompt` on Benchmark B with `0` constraint violations and `0` unrelated domain leaks.
5. **Iteration 4 (Intellectual Initiative & Anticipated-Correction Upgrade — `pushback_anticipator.py` & `critic.py`):**
   - Add pre-turn anticipation and post-draft detection for the 10 recurring intellectual failure modes + double-diagnosis failure reflection (`immediate_cause` + `detection_gap`).
   - **Gate:** Benchmark A dev + locked unseen holdout jump sharply with `0` false positives on benign terse/clarification turns.
6. **Iteration 5 (Research Institution, Independent Evidence Lineage & Structure-Aware Retrieval — `omega_core/research_institution.py` + `edge_engine.py`):**
   - Implement VoI Research-the-Research planner, native EN/ZH/RU/JA specialist query synthesis, claim/fingerprint syndication lineage deduplication, and hierarchical TOC/trie section retriever (`StructureAwareRetriever`).
   - **Gate:** Benchmark C & `intelligence_scoreboard` prove syndicated echo-chambers lose to single primary measurements and structure-aware retrieval beats flat chunking on exact section recall.
7. **Iteration 6 (4-Level Causal Capability Registry & Intelligence-Driven Outer Loop — `capability_registry.py` + `outer_loop.py`):**
   - Upgrade `capability_registry.py` with linked `ambition` + 4-level live verification (`Existence`, `Integration`, `Causality`, `Excellence`).
   - Upgrade `outer_loop.py` to optimize multi-axis intelligence fitness (`apex_benchmarks` held-in) gated by locked-holdout `goodhart_gap` veto + `omega e2e` non-regression, and run live autonomous candidate evaluation (proving both promotion of real lift and veto of a Goodhart-gaming patch).
8. **Iteration 7 (Adversarial Red-Testing, Zero-Lift Subtraction & Head-to-Head Proof):**
   - Prune any zero-lift component/prompt bloat exposed by Benchmark E ablation, run `omega_ab_bench` + `apex_benchmarks` comparing `backup/pre-apex-maximization` (`v0`) vs. final workspace, verify clean rollback safety, and deliver plain honest metrics.
