# OMEGA APEX Phase II — 13 Canonical Subsystems Map, Dependency Graph & SPEC_STANDARD Outcome Standards

Every active Phase II module is mapped to exactly one of the 13 canonical subsystems defined in `OMEGA_APEX_PHASE2_PLAN.md §4`, with an explicit owner, verified downstream consumer, dependency edges, and an uncompromising `SPEC_STANDARD.md` outcome standard (plain-language goal + explicit pass/fail kill condition).

## 1. Canonical 13-Subsystem Dependency Graph

```
Native AntiGem (Human Command Interface)
  -> Intent Compiler (maximizer.py / auto_intent.py)
  -> Maximization Engine (maximizer.py / pushback_anticipator.py / critic.py)
  -> Mission Kernel (mission_kernel.py -> Exocortex JSON read-only projection)
  -> [Research Institution | Experiments Lab | Execution Workforce]
  -> Independent Verification (baseline_audit.py / veriharness.py / phase2_benchmarks.py)
  -> Personal Knowledge (personal_memory.py / memory.py / raw_vault.py)
  -> Evolution Lab (controlled_rsi.py / outer_loop.py / proactive_scanner.py)
  -> Unified Acceptance Gate (omega e2e --suite ... | --all)
```

## 2. Module Ownership, Dependencies & Verified Consumers

| # | Canonical Subsystem | Owned Modules | Dependencies | Verified Downstream Consumer |
|---|---|---|---|---|
| 1 | Constitutional kernel | `kernel.py`, `tx_gate.py`, `first_principles.py`, `constitution.py`, `native/omega_pre_tool.c` | stdlib only | `adapters/antigem/pre_tool_guard.py`, `omega e2e --suite core` |
| 2 | Intent compiler | `maximizer.py`, `auto_intent.py`, `scope_ledger.py` | Constitutional kernel, Personal memory | `router.py`, `mission_kernel.py`, `phase2_benchmarks.py` |
| 3 | Mission kernel | `mission_kernel.py`, `mission.py`, `handoff.py` | Constitutional kernel, SQLite WAL | `antigem_command_center.py`, `exocortex/mission_queue.py` (projection), `proactive_scanner.py` |
| 4 | Human command interface | `antigem_command_center.py`, `adapters/antigem_android/*.kt`, `cli.py` | Mission kernel, Personal memory, Workforce, Evolution lab | AntiGem Android APK (`giorgibwork/antigem`), `omega e2e --suite android` |
| 5 | Cognitive runtime | `cognitive_kernel.py`, `critic.py`, `pushback_anticipator.py`, `reasoning_gate.py` | Constitutional kernel, Intent compiler | `router.py`, `stop_verify.py`, `omega e2e --suite intelligence` |
| 6 | Intelligence fabric | `workforce.py`, `fabric.py`, `llm_pool.py`, `jury.py` | Constitutional kernel, Resource intelligence | `mission_kernel.py`, `omega e2e --suite workforce` |
| 7 | Context compiler | `router.py`, `compact_anchor.py`, `attention_heads.py` | Intent compiler, Personal memory | `adapters/antigem/pre_invocation_router.py`, `perf_profiler.py` |
| 8 | Knowledge & evidence fabric | `research_institution.py`, `research.py`, `edge_engine.py`, `personal_memory.py`, `corpus_store.py`, `raw_vault.py` | Constitutional kernel, Capability gateway | `maximizer.py`, `antigem_command_center.py`, `omega e2e --suite research` |
| 9 | Capability gateway | `capability_registry.py`, `scrapling_daemon.py`, `local_services.py`, `omni_fetch.py`, `remote_mcp_bridge.py` | Constitutional kernel | `research.py`, `baseline_audit.py`, `omega e2e --suite core` |
| 10 | Resource intelligence | `perf_profiler.py`, `free_compute.py`, `cache_audit.py` | Capability gateway, Intelligence fabric | `workforce.py` (`WorkerBudgetGovernor`), `proactive_scanner.py`, `omega e2e --suite core` |
| 11 | Assurance & evaluation | `baseline_audit.py`, `phase2_benchmarks.py`, `apex_benchmarks.py`, `veriharness.py`, `wiring_audit.py` | Read-only isolation (never edited by RSI candidates) | `controlled_rsi.py`, `omega e2e --all` |
| 12 | Reliability & observability | `self_heal.py`, `experiment_lab.py`, `daemon.py`, `native/omega-daemon` | Constitutional kernel, SQLite WAL | `proactive_scanner.py`, `omega e2e --suite recovery` |
| 13 | Evolution laboratory | `controlled_rsi.py`, `outer_loop.py`, `proactive_scanner.py`, `skill_distill.py` | Assurance & evaluation, Mission kernel | Staged candidate queue (requires owner approval), `omega e2e --suite evolution` |

## 3. Unified Outcome Standards (`SPEC_STANDARD.md` Compliant)

### Maximizer (`maximizer.py`)
An output only satisfies this module if one messy, incomplete sentence from the operator is transformed into a complete, immutable-request mission contract that recovers the true objective, preserves the exact scope and authorization mode, enforces every relevant personal and financial boundary, proposes at least ten materially distinct mechanisms before narrowing, surfaces the eight missing follow-up blind spots, and diagnoses both technical and intelligence failures when disappointed. If the output silently expands advice or planning into execution, drops personal bans, pushes generic consensus filler, or cries wolf on clean requests, the output fails completely.

### Research Institution (`research_institution.py`)
An output only satisfies this module if research starts backward from the real decision being made, covers all ten independent evidence lanes including native non-English practitioner sources and hostile disconfirming evidence, collapses syndicated reprints into a single evidence lineage family, extracts exact structural spans with exceptions and tables intact, separates raw fetch volume from true decision quality, and marks any unexecuted strategy honestly as non-treatment. If ten blog reprints are counted as ten independent confirmations, flat chunking slices away critical caveats, or unavailable live search pretends to have run, the output fails completely.

### Experimental Intelligence Lab (`experiment_lab.py`)
An output only satisfies this module if competing mechanisms are ranked by value of information, tested in repeated randomized order against a matched baseline and negative control, graded with honest uncertainty bounds and explicit rejection criteria, persisted atomically so sudden process death resumes without losing or duplicating a single trial, and forced to pivot hypotheses when stalled. If a run fabricates precision from tiny samples, ignores a contaminated negative control, loses completed work on interruption, or repeats stalled dead ends, the output fails completely.

### Unified Intelligence Workforce (`workforce.py`)
An output only satisfies this module if every model route is qualified live across all ten capability dimensions, tasks are checkpointed before execution so mid-flight outages resume on another qualified free route with zero duplicate side effects and zero unauthorized spend, any capability drop is disclosed plainly, and two identical failures immediately halt blind retries for shared-layer diagnosis. If a missing model pretends to be qualified, a failover triggers paid billing or duplicate actions, or a broken shared dependency triggers a retry storm, the output fails completely.

### Mission Kernel (`mission_kernel.py`)
An output only satisfies this module if long-running missions follow strict legal state transitions keeping execution completion separate from verified evidence and user satisfaction, lock the original request against mutation, reject stale worker commits and stale approvals after contract revisions, route uncertain post-crash external effects into reconciliation rather than blind retries, and project legacy queues as a read-only view of one canonical truth. If a crashed consequential action blindly fires twice, a stale worker overwrites newer state, or an old approval authorizes a changed contract, the output fails completely.

### Personal Intelligence Memory (`personal_memory.py`)
An output only satisfies this module if every stored fact carries verifiable provenance and evidence, durable operator rules stay permanently separated from temporary single-task instructions, superseding any underlying fact immediately invalidates all dependent derived summaries, and counterfactual constraint flips visibly change downstream decisions while irrelevant noise leaves them untouched. If unverified claims enter memory, stale summaries keep steering decisions after being superseded, or core personal constraints are forgotten, the output fails completely.

### Native AntiGem Command Center (`antigem_command_center.py` + `adapters/antigem_android/*.kt`)
An output only satisfies this module if the native Android interface extends the existing AntiGem app cleanly across all seven command surfaces over a versioned reconnectable event stream, warns prominently whenever state is stale or disconnected, and blocks execution of any approval whose underlying contract has changed. If stale or missing data ever masquerades as a healthy idle mission, an outdated tap executes a modified action, or a separate wrapper app replaces the native UI, the output fails completely.

### Performance & Resource Intelligence (`perf_profiler.py`)
An output only satisfies this module if every claimed speedup and overhead cut is backed by live median, worst-case, and tail latency distributions on real paths, keeping learning and memory inspectable while eliminating repeated hook overhead, duplicate context injection, redundant replay network calls, and idle wake locks without degrading intelligence quality. If optimizations rely on synthetic guesses, freeze inspectable memory in opaque binaries, or trade away real correctness for vanity speed, the output fails completely.

### Controlled Recursive Improvement & Specialist Forge (`controlled_rsi.py`)
An output only satisfies this module if every self-improvement candidate traces a real failure through double diagnosis, competing fixes, independent holdout checks, and cold review before staging for explicit human activation, permanently locking evaluators, policy gates, financial floors, and hidden benchmarks against candidate edits while distilling repeated expensive reasoning into fast local primitives. If any candidate touches its own judge, drops failures from its denominator, counts missing evidence as passing, or promotes itself without owner approval, the output fails completely.

### Proactive Opportunity Scanner (`proactive_scanner.py`)
An output only satisfies this module if bounded background scans surface verified regressions, unfinished obligations, contradictions, and genuine free-resource discoveries while staying strictly silent on speculation, noise, and duplicate alerts. If the scanner spams unverified tips, burns unbounded time or battery, or buries a serious regression under filler, the output fails completely.

### Baseline Assurance & Evaluation (`baseline_audit.py` + `phase2_benchmarks.py`)
An output only satisfies this module if every check defaults to failure, exposes fake-healthy fallback services, empty or bot-blocked web pages, missing binaries, and unavailable external judges, and evaluates real challengers head-to-head against a frozen baseline on episode-split private history without temporal leakage. If a broken boundary, bot wall, or unavailable judge silently returns a passing grade, the output fails completely.
