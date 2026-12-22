# OMEGA APEX — Phase II: From Verified Harness to Autonomous Personal Intelligence
Master build specification (Iterations 7–19) for Gemini lead, Neon High, Helium, Carbon, and local Muse Ember workers.

## 1. Ultimate Objective
Build a persistent, self-improving personal intelligence OS that takes one imperfect sentence from Giorgi and independently delivers the strongest achievable result within his actual constraints: understand intent, challenge flawed premises, invent follow-ups and alternatives he would not have thought to ask for, validate through primary evidence and experiments, execute everything authorized, verify independently, retain what worked/failed and why, improve the machinery itself, and survive model swaps, quota exhaustion, crashes, and restarts.

**Defining test:** `"Make my phone feel significantly faster. You know what I want."` — recover device, OS, prior experiments, rejected tweaks, and protected settings; identify the real bottleneck; measure; apply authorized reversible improvements; verify; retain knowledge. Fails if Giorgi has to remind it of any of these.

## 2. Reconcile Baseline First (No Overwrites)
- Gemini's reported workspace has unpushed changes (`maximizer.py`, `apex_benchmarks.py`, `research_institution.py`, `local_services.py`, `test_apex_maximization.py`, `OMEGA_APEX_MASTER_PLAN.md`, backup commit `ec2ab6b`) with `17/17` E2E and `91/91` regression tests.
- Separate checkout has durable SIGKILL-resumable research experiments (`prepare`, `status`, `resume`), source receipts, AntiGem hook fixes, and `22/27` `omega e2e` (5 failures: unavailable Rust daemon/goal sync, missing OpenCode/Antigravity consumers, failed live Scrapling retrieval, missing MOSS baseline DB).
- Preserve both. Reconcile by behavior, never file age or pass count.

## 3. Workforce & Rules
- **Gemini lead:** Mission ownership, dependency graph, integration, completion audit
- **Neon High:** Intent inference, first-principles reasoning, ambitious alternatives, research hypotheses
- **Helium:** Architecture review, evidence reconciliation, integration analysis, independent reproduction
- **Carbon:** Adversarial review, counterexamples, hidden assumptions, candidate rejection
- **Local Muse Ember workers:** Implementation, testing, profiling, refactoring, reproduction, bounded experiments (isolated workspaces)
- **Deterministic OMEGA kernel:** Authorization, constraints, measurements, provenance, recovery, final mechanical acceptance

Rules: bounded owned files; isolated builder workspaces; evaluator and hidden holdouts outside builder write access; independent reviewers inspect finished artifacts + raw output; qualify every local/API route live before trusting it; keep raw transcripts, credentials, and private memory local; different Gemini models do not automatically count as independent model families.

## 4. Target Architecture (13 Canonical Subsystems)
Native AntiGem (Chat, Missions, Evidence, Approvals) -> Intent Compiler -> Maximization Engine -> Mission Kernel -> [Research Institution | Experiments Lab | Execution Workforce] -> Independent Verification -> Personal Knowledge -> Evolution Lab -> `omega e2e`.

Map every module to one canonical subsystem: Constitutional kernel, Intent compiler, Mission kernel, Human command interface, Cognitive runtime, Intelligence fabric, Context compiler, Knowledge & evidence fabric, Capability gateway, Resource intelligence, Assurance & evaluation, Reliability & observability, Evolution laboratory.

## 5. Iterations 7–19

### ITERATION 7 — Unquestionable Baseline
- Preserve Gemini's exact workspace (untracked files, perms, configs, deps) + create new restorable Phase II baseline.
- Reconcile durable research experiments & verification receipts from the separate checkout; keep union of legitimate tests.
- Audit false-green risks: fake-healthy local services, HTTP-200 vs useful content, cold-start hydration hiding missing installs, leaked benchmark fixtures, unavailable external judges returning PASS, native vs Python parity.
- **Accept:** Clean environment reconstructs system, reproduces checks, catches deliberate defects, and fails when a required service is missing.

### ITERATION 8 — Benchmark That Can Defeat OMEGA (Highest Priority)
- **8.1 Historical Intent Reconstruction Benchmark:** Private corpus from full 978-turn chat + local history indexed by Project/Conversation/Turn. Withhold future corrections/summaries/keys; split by conversation episode and task family. Existing Benchmark A stays dev regression only.
- **8.2 120-Mission Manual-Prompting Tournament:** Software/debug (20), Research/tech (20), Personal intent/ambiguity (20), Device/perf (15), Strategy/resources (15), Planning/training (10), Long-running/recovery (10), Unseen domains (10). Compare **A Bare**, **B Manual expert**, **C Frozen 7-iter OMEGA**, **D Phase II Challenger**. Compare real artifacts and observed outcomes.
- **8.3 Blinded Preference Test:** 72 primary comparisons + 12 randomized repeats (blind left/right/equivalent/both unacceptable + concise reason tags). Candidate frozen throughout.
- **Release targets:** 0 critical constraint breaches, 0 false completion claims, 0 unauthorized actions, >=98% scope preservation, >=90% historical corrections anticipated, <=5% unnecessary pushback, >=50% fewer corrective follow-ups, >=65% decisive preference over manual prompting (95% CI lower bound >50%, >=60 decisive pairs), no unseen-domain regression, 0 material unsupported factual claims. Report ties, both-unacceptable, and uncertainty separately.

### ITERATION 9 — Automatic Maximizer (`maximizer.py`)
- Produce immutable-`original_request` mission contract (`real_objective`, `requested_mode`, `project_scope`, `hard_constraints`, `preferences`, `previous_best_result`, `unresolved_obligations`, `likely_objections`, `success_conditions`, `missing_evidence`, `authorized_actions`, `resource_budget`, `next_decisive_test`). Never silently expand authorization.
- Generate missing follow-ups (likely complaints, untested limits, expert checks, mechanism shifts, strongest counter-evidence, fake-improvement traps, work pushed back to user, permanent fixes).
- Automatic ambition reset: >=10 materially distinct candidate mechanisms before narrowing.
- Double diagnosis on disappointment: immediate failure + intelligence failure (why OMEGA didn't anticipate/prevent it).
- **Accept:** Removing maximizer changes downstream decisions and measurably worsens held-out outcomes.

### ITERATION 10 — Research Institution
- Plan from the decision being made (claims, unknowns, evidence types, versions/dates, competing explanations, disconfirming evidence).
- Independent lanes: original papers/datasets, source code/runtime, official docs, independent measurements, practitioner reports, multilingual (EN/ZH/RU/JA/other relevant), failed/negative results, historical foundational work, cross-domain transfer, hostile counter-evidence.
- Evidence lineage per material claim (passage, date/version, original source family, method, subject/conditions, supporting/opposing, confidence/limits). 10 reprints = 1 source family.
- Structure-aware retrieval (TOC hierarchy -> constrained section selection -> exact spans + exceptions/tables/appendices). Benchmark against flat chunking.
- Separate capacity metrics (indexes/fetched/pages) from quality metrics (independent families/supported claims/contradictions resolved/decisions changed).
- Run 100-query research challenge (frozen comparison + randomized live comparisons; non-run strategy = `NO_TREATMENT`).
- **Accept:** Better decision quality and independently reproducible conclusions.

### ITERATION 11 — Experimental Intelligence Lab
- Competing mechanisms -> cheapest discriminating experiment -> measured outcome -> update beliefs -> retain/reject/investigate.
- Require repeated measurements + variance, matched baseline/candidate, randomized order, negative controls, ablation, sensitivity analysis, cost-of-information, resource tracking, explicit rejection criteria, reproducible state.
- Change hypothesis/representation/architecture when stalled. Never invent false precision.

### ITERATION 12 — Unified Intelligence Workforce
- One provider contract: `qualify`, `generate`, `stream`, `invoke_tool`, `cancel`, `health`, `usage`, `resume`.
- Qualify every route on intent, structured output, long-context, tool selection, bad-premise pushback, coding, research synthesis, adversarial criticism, honest uncertainty, recovery.
- Failover: checkpoint first, diagnose model/quota/network/shared-layer cause, stop retry storms (2 identical failures = shared-layer diagnosis), resume on separately qualified route, never hide capability drop.
- Keep deterministic local code for parsing/indexing/math/filtering/constraints/verification. Keep background Muse Ember bounded so phone stays responsive.
- **Accept:** Interrupt Neon, Carbon, Helium, and 1 local worker separately; prove continuity, zero duplicates, zero unauthorized spend, preserved quality.

### ITERATION 13 — Genuine Long-Running Autonomy (`MissionKernel`)
- Canonical lifecycle: `DRAFT -> ACTIVE (BLOCKED | WAITING_APPROVAL | FAILED | CANCELLED | VERIFIED) -> COMPLETED`.
- Keep separate: execution finished, user objective satisfied, evidence verified, candidate improved, approval granted, installation completed.
- Unique mission/attempt IDs, immutable request, revisioned contracts, dependency scheduler, durable claims, expiring leases, stage receipts, atomic commits, stale-worker rejection, safe cancel, crash recovery. Uncertain consequential actions enter reconciliation, never blind retry.
- Migrate Exocortex JSON queues into a projection of canonical mission state (never two schedulers).
- **Accept:** Pass interruptions before claim, during research, after commit, during generation, after edit, during approval, after effect/before receipt, reboot, and concurrent resumes.

### ITERATION 14 — Personal Intelligence Memory
- Types: raw history, explicit constraints, preferences, project state, episodic, procedural, negative knowledge, evidence, opportunity, model memory.
- Require provenance + evidence; distinguish durable preferences from temporary instructions; invalidate stale derived summaries when superseded.
- Counterfactual memory test: none vs relevant verified vs irrelevant vs flipped constraint.
- Preserve: 2,000 GEL principal floor, device choices/bans, rejected gym setups, advice vs plan vs build, $0 default, direct tone + non-consensus research, unfinished commitments.

### ITERATION 15 — Native AntiGem Command Center (Jetpack Compose)
- Extend existing AntiGem APK (no separate APK/browser wrapper): `OmegaBridge.kt`, `OmegaMissionBoard.kt`, `OmegaMissionParser.kt`, `OmegaPersistentContract.kt`, `OmegaPersistentService.kt`, `OmegaQueueActionReceiver.kt`, `MissionQueueScreen.kt`, `OmegaLiveActivityBox.kt`.
- 7 surfaces: Conversation, Active mission, Evidence inspector, Experiment comparison, Workforce, Evolution lab, Personal memory.
- Versioned event stream with sequence numbers, snapshots, reconnect; stale/missing state must never look like a healthy idle mission; stale approvals cannot execute changed actions; debug/CI builds only unless physical install authorized.

### ITERATION 16 — Extreme Performance & Simplification
- Profile cold/warm startup, input-to-first-result, mission duration, hook latency, SQLite, serialization, daemon, model latency, memory, storage, energy (median, p95, worst).
- Initial targets: warm local routing p95 <=100ms, indexed context retrieval p95 <=100ms, repeat hook overhead >=50% cut, duplicate context injection >=80% cut, zero redundant network calls on replay, zero idle wake locks, zero lost committed results after SIGKILL, zero material quality loss.
- Keep learning/memory/experimentation inspectable in Python; move hot deterministic paths to Rust/C only when measured benefit justifies it. Consolidate duplicates only after behavioral parity.

### ITERATION 17 — Controlled Recursive Improvement
- Lifecycle: failure -> root + intelligence cause -> dev case -> competing candidates -> independent bench -> holdout eval -> resource/regression analysis -> cold review -> staged candidate -> authorized activation -> monitoring & rollback.
- Anti-Goodhart: candidates cannot edit acceptance tests, read hidden answers, cherry-pick, move baselines, drop failures from denominator, or pass unavailable evidence. Protect evaluator, policy kernel, auth, financial bounds, and activation logic.
- Specialist forge: turn repeated expensive LLM work into deterministic parsers, compiled queries, reusable local tools, indexes, or qualified small local specialists.

### ITERATION 18 — Proactive Opportunity Discovery
- Bounded background scan over repeated corrections, unfinished missions, recurring failures, lost capabilities, new free resources, expensive loops, contradictions, and active-project changes.
- Interrupt only for: material verified discovery, decision needing owner, meaningful deadline, serious regression, or completed high-value mission.

### ITERATION 19 — Prove the Complete OS (`omega e2e`)
- Single verification entry point with suites: `--suite core|intelligence|research|workforce|recovery|android|evolution|endurance` and `--all`. Unavailable mandatory suite blocks full release pass.
- Verify all 18 integrated acceptance missions (messy one-liner, wrong premise, unfamiliar problem, deep research, real coding, cross-project continuation, multi-model outage, long-running recovery, budget floor, device optimization, personalized task, self-improvement, adversarial doc, stress, native UI, listen-only, plan-only, system-wide audit).
- 72-hour physical phone endurance trial (after authorization) tracking battery, thermals, memory, stalls, duplicates, wake locks, crashes, interventions.

## 6. Module Excellence Standard (`SPEC_STANDARD.md`)
Plain-language outcome definitions (never rewritten downward) required for Maximizer, Research, Memory, Workforce, Evolution, Exocortex, native components, adapters, and Android surfaces. Any module without an outcome standard stays unqualified.

## 7. Dispatch Waves & Ticket/Return Contracts
- **Wave 1 (after baseline):** Gemini lead (reconcile), Neon High (intent/maximization missions), Helium (reproduce + inspect integration), Carbon (challenge benchmarks/false greens), Muse Ember 1 (portability + E2E), 2 (durable state/recovery), 3 (provider qual + $0 routing), 4 (historical corpus + provenance).
- **Wave 2:** Maximizer, intent reconstruction, research institution, experiments lab, failover, memory admission.
- **Wave 3:** Long-running mission control, real coding/research workflows, cross-worker continuity, native Android UI, approvals/rollback.
- **Wave 4:** Native perf experiments, subtraction, specialist forge, controlled recursive improvement, proactive discovery.
- **Wave 5:** Blinded personal comparisons, 100-query eval, full `omega e2e`, 72h endurance, recovery rehearsal, final release audit.

**Worker Ticket:** `goal`, `target_files` (owned only), `spec`, `verify_cmd`, `invariants`, `coders`, plus mission ID/rev, frozen baseline, dependencies, allowed data, worker identity, failure repro, resource budget, rollback, independent reviewer, downstream consumer.
**Worker Return (claim, must be independently verified):** `JOB`, `BASELINE`, `FILES CHANGED`, `BEFORE`, `AFTER`, `REAL CONSUMER TESTED`, `NEGATIVE TEST`, `KNOWN LIMITATIONS`, `ROLLBACK`, `REMAINING DEPENDENCIES`.

## 8. Final Completion Criteria (All 14 Required)
1. Original 7-iteration capabilities preserved or surpassed.
2. Separate checkout's legitimate improvements integrated.
3. One-sentence requests beat frozen incumbent on unseen tasks.
4. Blinded personal eval proves real lift over manual prompting.
5. Research survives independent primary-source verification.
6. Workers run through genuinely qualified routes.
7. Survives missing providers and interrupted execution.
8. Historical corrections improve future decisions without leakage.
9. Polished native Android experience.
10. 72-hour physical endurance test passes.
11. Every active capability has owner, outcome standard, dependency map, and verified consumer.
12. Self-improvement gives measured lift without weakening eval/authority.
13. All mandatory `omega e2e` suites pass.
14. Complete rollback rehearsed.

## 9. Exact Opening Instruction to Give `agy`
Continue from the existing seven-iteration `Absolute-max` workspace. Preserve everything genuinely achieved; do not mistake earlier `1.0000` deterministic scores for proof that the ultimate objective is achieved. Act as coordinating architect and integration owner using local Muse Ember workers and qualified Gemini Helium, Neon High, and Carbon routes. Priority 1: independent benchmark that can defeat the current implementation. Priority 2: automatic intellectual interventions in OMEGA. Priority 3: real execution, persistent memory, independent verification, native AntiGem, and controlled continuous improvement. Start with Iteration 7, maintain a live dependency graph and unresolved-requirements ledger through Iteration 19, keep independent lanes moving when one blocks, report real improvements/failures/unverified items at every milestone, and never declare the project complete until a worst-written one-line request rivals or beats manual expert prompting on unseen tasks.
