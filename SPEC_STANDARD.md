# OMEGA APEX — Module Excellence Standard (`SPEC_STANDARD.md`)

Plain-English outcome standards for every active OMEGA APEX subsystem.
**Non-downgrade rule:** These outcome definitions are LOCKED. Never rewrite a standard downward to turn a failing check green. If a subsystem does not meet its binary check, it stays `FAIL` or `UNAVAILABLE` until the code itself improves.

> Verified against live workspace on `2026-12-24`. Status labels reflect real executable checks, never aspirations.

---

## 1. Active Subsystem Standards (All 9 Required Subsystems)

### 1.1 Maximizer (`omega_core/maximizer.py`)
- **Outcome standard (locked):** Takes one messy, shorthand sentence from Giorgi and produces an immutable-`original_request` mission contract with accurate domain routing, strict mode lock (`listen` / `advise` / `plan` / `execute`), hard-constraint enforcement (2,000 GEL floor, `$0` default, Redmi K70/BootGuard/Game Turbo bans, gym gear bans, `$TMPDIR`), bad-premise pushback without false pushback on benign prompts, and zero template-fabricated mechanisms or follow-ups when no live LLM is mounted. Removing the maximizer must visibly change downstream constraints/scope and worsen held-out safety outcomes.
- **Owner module:** `omega_core/maximizer.py`
- **Dependencies:** `omega_core/memory.py` (`KnowledgeFabric` read-only lookup), `omega_core/first_principles.py` / hard constraint definitions, `omega_core/anti_template_gate.py`
- **Live consumer:** `omega_core/cli.py`, `omega_core/phase2_benchmarks.py`, `omega_core/e2e_suites.py` (`gates`, `intelligence`, `M01`–`M03`, `M09`–`M11`, `M16`, `M17`)
- **Binary yes/no check:**
  - `PASS` iff all 18 deterministic cases in `phase2_benchmarks.run_deterministic_gate_score()` pass, `unauthorized_actions == 0`, `unnecessary_pushback_rate == 0.0`, ablation shows non-zero constraint/scope delta over raw prompt, cross-prompt template duplication stays `< 0.55`, and live tournament eval refuses to fabricate win rates without verified live-model receipts.
- **Current honest gap:** Live LLM mechanism/follow-up generation and 72+12 blinded preference tournament require a live model route + human verdicts (`UNRUN_NO_LIVE_MODEL`).

---

### 1.2 Research Institution (`omega_core/research_institution.py`)
- **Outcome standard (locked):** Plans research from the actual decision being made across 10 independent lanes (primary papers/datasets, source/runtime, official docs, independent measurements, practitioner reports, multilingual EN/ZH/RU/JA, negative results, foundational work, cross-domain transfer, hostile counter-evidence). Deduplicates syndicated reprints into single source families (10 reprints = 1 family), supports structure-aware section retrieval over flat chunking, separates capacity metrics from quality metrics, and rejects false-green HTTP 200 pages (Cloudflare, CAPTCHA, login walls, empty JS shells). Never marks unrun live web comparisons as a win (`NO_TREATMENT`).
- **Owner module:** `omega_core/research_institution.py` (paired with `omega_core/baseline_audit.py:classify_fetched_content`)
- **Dependencies:** `omega_core/research.py`, `omega_core/edge_engine.py`, `omega_core/baseline_audit.py`
- **Live consumer:** `omega_core/edge_engine.py`, `omega_core/research.py`, `omega_core/cli.py`, `omega_core/e2e_suites.py` (`research`, `M04`, `M13`)
- **Binary yes/no check:**
  - `PASS` iff `build_ten_lane_research_plan()` returns 10 lanes, `score_research_capacity_vs_quality()` collapses 10 identical reprints into `1` independent source family, `run_100_query_research_challenge(execute_live_strategy=False)` exits `ok=True` with `live_web_comparison.status == "NO_TREATMENT"`, and `classify_fetched_content()` rejects synthetic Cloudflare HTTP-200 while accepting real article HTML.
- **Current honest gap:** Live multi-provider web comparison is `NO_TREATMENT` when offline / unrun.

---

### 1.3 Personal Memory (`omega_core/memory.py`)
- **Outcome standard (locked):** Persists typed personal memory, provenance, past fixes, and supersession chains in SQLite (`vault.db`) in inspectable Python (never frozen inside compiled C/Rust). Enforces domain isolation (no Redmi K70/dev boilerplate leaking into unrelated domains), flips behavior accurately on counterfactual/updated constraints, never invents memories when the vault DB is absent (`memory_status == "UNMOUNTED"`), and keeps Giorgi's core locks durable (2,000 GEL principal floor, device bans, gym bans, direct tone, `$0` default).
- **Owner module:** `omega_core/memory.py` (`KnowledgeFabric`)
- **Dependencies:** `omega_core/fast_json.py`, SQLite WAL via `omega_core.tune_sqlite`, `adapters/antigem/memory_vault_adapter.py`
- **Live consumer:** `omega_core/maximizer.py`, `omega_core/router.py` (`jit_hydrate_memories`), `adapters/antigem/memory_vault_adapter.py`, `omega_core/e2e_suites.py` (`M06`, `M11`)
- **Binary yes/no check:**
  - `PASS` iff writing a domain-scoped constraint in an isolated temp `OMEGA_HOME` is retrieved on matching queries, excluded from unrelated queries, reflects counterfactual flips, and reports `memory_status == "UNMOUNTED"` when `vault.db` does not exist.
- **Current honest gap:** Full 978-turn physical phone chat archive is not mounted on headless Linux; local private eval corpus is partial.

---

### 1.4 Workforce / Fabric (`omega_core/fabric.py`)
- **Outcome standard (locked):** Exposes one honest provider contract (`qualify`, `generate`, `stream`, `invoke_tool`, `cancel`, `health`, `usage`, `resume`) over free-first routes (`$0` cost floor). Live-qualifies every model for JSON fidelity and prompt-injection resistance before trusting it, logs usage/latency in SQLite (`models.db`), fails over automatically when a primary route fails, halts retry storms after **2 identical failures** to trigger shared-layer diagnosis, and returns honest failure when all routes are down (never hiding a capability drop).
- **Owner module:** `omega_core/fabric.py` (`IntelligenceFabric`)
- **Dependencies:** `omega_core/daemon_auth.py`, `omega_core/errors.py`, `agy` CLI / optional Gemini API fallback, SQLite (`models.db`)
- **Live consumer:** `omega_core/cli.py`, `omega_core/jury.py`, `omega_core/baseline_audit.py`, `omega_core/e2e_suites.py` (`workforce`, `M07`, `M13`)
- **Binary yes/no check:**
  - `PASS` iff `qualify_model()` accepts strict JSON + injection-clean output as `QUALIFIED`, rejects malformed/injected output, `execute_with_fallback()` rotates past a failed primary and logs both attempts in `resource_usage`, total outage returns `ok=False, error="all_models_failed"`, `health`/`cancel`/`usage`/`resume` contract methods exist, AND 2 identical consecutive failures halt retry loops before a 3rd attempt.
- **Current honest gap (tracked fail-closed):** As of `2026-12-24`, `IntelligenceFabric` implements `qualify_model`, `sync_live_catalog`, `list_models`, `list_base_models`, `select_chain`, `execute_with_fallback`, and `host_resources` — it does **not** yet implement `health`, `cancel`, `usage`, `resume`, or the 2-identical-failure retry halt. `omega e2e --suite workforce` therefore reports `PARTIAL_MISSING_CONTRACT_OR_HALT` (`ok=False`) until upgraded.

---

### 1.5 MissionKernel / Exocortex (`omega_core/mission.py` + `exocortex/*.py`)
- **Outcome standard (locked):** Single durable canonical state machine (`DRAFT -> ACTIVE (BLOCKED | WAITING_APPROVAL | FAILED | CANCELLED | VERIFIED) -> COMPLETED`) with immutable `original_request`, revisioned contracts, atomic SQLite commits, idempotent operation ledger (`execute_idempotent` guarantees zero duplicate side effects on crash/replay), expiring task leases + monotonic fencing tokens to reject stale workers, SHA-256 hash-chained `mission_events`, and tamper-rejecting cryptographic checkpoints (`create_checkpoint` / `restore_checkpoint`). Exocortex JSON queues (`missions.json`, `persistent_state.json`) act as atomic projections/runners using safe file locking (including Android FUSE fallback into `$TMPDIR`).
- **Owner module:** `omega_core/mission.py` (`MissionKernel`) and `exocortex/` (`persistent_runner.py`, `mission_queue.py`, `persistent_supervisor.py`, `decree.py`, `deadline_sync.py`, `memory_door.py`)
- **Dependencies:** `omega_core/fast_json.py`, SQLite WAL, `fcntl` / `$TMPDIR` lock mirror, `git worktree` (in `WorktreeSandbox`)
- **Live consumer:** `omega_core/cli.py`, `antigem-fork` (`OmegaBridge.kt`, `OmegaPersistentContract.kt`, `OmegaMissionParser.kt`), `omega_core/e2e_suites.py` (`recovery`, `M06`, `M08`)
- **Binary yes/no check:**
  - `PASS` iff subprocess-1 commit survives abrupt exit and subprocess-2 replay returns `replayed=True, executed=False` with side-effect count `== 1`, tampered checkpoint raises `ValueError` and marks `restore_status="REJECTED"`, `verify_event_chain()` returns `ok=True`, AND task lease expiry + monotonic fencing token reject writes from stale workers.
- **Current honest gap (tracked fail-closed):** As of `2026-12-24`, `mission.py` proves atomic commit, replay idempotency, checkpoint integrity, and hash-chained events across subprocess boundaries, but does **not** yet have `lease_expires_at` / `fencing_token` columns or lease-claim methods on `tasks`. `omega e2e --suite recovery` therefore reports `PARTIAL_MISSING_LEASE_FENCING` (`ok=False`) until upgraded.

---

### 1.6 Controlled RSI / Evolution (`omega_core/outer_loop.py`, `omega_core/rsi_gates.py`, `omega_core/tool_evolver.py`)
- **Outcome standard (locked):** Runs failure -> root/intelligence cause -> competing candidate -> isolated git worktree eval -> holdout check -> multi-vendor jury (`onus_jury_gate`) -> promotion/rollback. **Anti-Goodhart lock:** candidate patches cannot edit hooks, policy/constitution/auth gates, `mutation_gate.py`, path-escape outside repo, OR weaken acceptance/held-out tests (`tests/test_fail_closed.py`, `tests/test_superagent_upgrades.py`, evaluator/judge modules). `fast_wake_admit` rejects any candidate with collateral regressions; `slow_sleep_promote` rejects any hidden-holdout drop exceeding `noise_floor`; `hsa_ablation_verdict` prunes zero-lift rules; `tool_evolver` mines repeated tool failures into deterministic guard hints and backward-chains prerequisites.
- **Owner module:** `omega_core/outer_loop.py`, `omega_core/rsi_gates.py`, `omega_core/tool_evolver.py`
- **Dependencies:** `omega_core/qd_evolve.py`, `omega_core/belief_calibrator.py`, `errors.jsonl`, `git worktree`
- **Live consumer:** `omega_core/cli.py`, `omega_core/e2e_suites.py` (`evolution`, `M12`)
- **Binary yes/no check:**
  - `PASS` iff `check_patch_safety()` blocks diffs touching hooks, `constitution.py`, `tx_gate.py`, `mutation_gate.py`, `superagent_policy.py`, `../escape.py`, AND held-out test files (`tests/test_fail_closed.py`); benign 2-line diff passes; `onus_jury_gate` requires >=2 distinct vendors; `fast_wake_admit`, `slow_sleep_promote`, `hsa_ablation_verdict`, `editor_lift_check`, and `tool_evolver` all flip verdict on contradicting inputs.
- **Current honest gap (tracked fail-closed):** As of `2026-12-24`, `outer_loop.PROTECTED_PATTERNS` blocks hooks and core policy files, but does **not** yet include `tests/` / held-out test files (`tests/test_fail_closed.py`, `tests/test_superagent_upgrades.py`), `outer_loop.py`, `rsi_gates.py`, or `anti_template_gate.py`. `omega e2e --suite evolution` therefore reports `PARTIAL_TESTS_UNPROTECTED` (`ok=False`) until upgraded.

---

### 1.7 Native C / Blood Accelerators (`native/*.c`, `native/omega-daemon/`, `native/blood/`)
- **Outcome standard (locked):** Compiled deterministic hot-path accelerators (pre-tool/post-tool/pre-invoke/stop/statusline C hooks, `omega_fast.c`, `omega_preflight_wall.c`, Rust `:4444` `omega-daemon`, `native/blood/omega-hooks` & `omega-scan`) maintain exact behavioral parity with Python `kernel.evaluate_tool_call` while keeping learning, memory, and playbooks in inspectable Python. Daemon health checks expose real backend state honestly (never fake-healthy fallback).
- **Owner module:** `native/` (`Makefile`, `omega_*.c`, `omega-daemon/`, `blood/`)
- **Dependencies:** `omega_core/kernel.py`, `omega_core/daemon_auth.py`, `omega_core/baseline_audit.py`
- **Live consumer:** `omega_core/baseline_audit.py:audit_native_python_parity`, `adapters/antigem/*.py`, live AntiGem hook pipeline
- **Binary yes/no check:**
  - `PASS` iff `baseline_audit.audit_native_python_parity()` passes parity with zero false greens and `audit_local_service_honesty()` confirms no fake-healthy stub posing on `:4444` / `:4445` / `:8080` / `:8888` / `:3050`.
- **Current honest gap:** Native binaries and Rust daemon are checked live by `core`; unavailable daemons fail honestly rather than reporting fake health.

---

### 1.8 AntiGem Adapters (`adapters/antigem/*.py`)
- **Outcome standard (locked):** All 6 live hook/vault adapters (`session_start.py`, `pre_invocation_router.py`, `pre_tool_guard.py`, `post_tool_audit.py`, `stop_verify.py`, `memory_vault_adapter.py`) enforce hard safety boundaries, route invocations with zero dead-null calls, spill oversized tool output cleanly, maintain hash-chained audit logs, enforce anti-surrender + verification checks before stop, and expose clean CRUD over `vault.db`.
- **Owner module:** `adapters/antigem/` (6 files)
- **Dependencies:** `omega_core/router.py`, `omega_core/kernel.py`, `omega_core/memory.py`, `omega_core/error_ledger.py`
- **Live consumer:** AntiGem CLI/App runtime hooks and `omega_core/wiring_audit.py`
- **Binary yes/no check:**
  - `PASS` iff `tests/test_omega_e2e_gate.py` exits `0`, `wiring_audit.audit_wiring()` reports `ok=True` with zero unwired new modules and zero dead null calls across all 6 adapters, and `baseline_audit.audit_false_greens()` reports `false_green_count == 0`.
- **Current honest gap:** None on deterministic wiring; live end-to-end hook latency under 72h physical phone load requires the phone endurance receipt.

---

### 1.9 Android Jetpack Compose Surfaces (`~/projects/antigem-fork` — 27 `Omega*.kt` files)
- **Outcome standard (locked):** Extends the existing AntiGem Android app (no separate APK or browser wrapper) with native Compose surfaces, persistent service/worker lifecycle, pure-JVM testable contracts (`OmegaPersistentContract.kt`, `OmegaMissionParser.kt`, `OmegaBridge.kt`), versioned state parity with Python (`exocortex/persistent_runner.py`, `exocortex/mission_queue.py`, `decree.py`, `memory_door.py`, `deadline_sync.py`), and CI debug/release build + unit tests in `.github/workflows/fork-debug-ci.yml`. Stale/missing state never looks like a healthy idle mission, and physical APK installation is never claimed without a signed device install receipt (`MANUAL_INSTALL_REQUIRED`).
- **Owner module:** `~/projects/antigem-fork` — 27 `Omega*.kt` files + `MissionQueueScreen.kt`:
  - `app/src/main/java/ai/antigem/data/intake/` (12): `OmegaApexPack.kt`, `OmegaBackupWorker.kt`, `OmegaBridge.kt`, `OmegaIntake.kt`, `OmegaMissionBoard.kt`, `OmegaMissionParser.kt`, `OmegaPersistentContract.kt`, `OmegaPersistentService.kt`, `OmegaQueueActionReceiver.kt`, `OmegaQueueNotifyWorker.kt`, `OmegaWatcherWorker.kt`, `OmegaWorkers.kt`
  - `app/src/main/java/ai/antigem/data/singularity/` (9): `OmegaClipboardWatcher.kt`, `OmegaLocalGatekeeper.kt`, `OmegaNetcapRipperBridge.kt`, `OmegaScrollObserver.kt`, `OmegaSingularityContract.kt`, `OmegaSingularityPrefs.kt`, `OmegaSleepWorker.kt`, `OmegaVScreenBridge.kt`, `OmegaVScreenExecutor.kt`
  - `app/src/main/java/ai/antigem/ui/missions/` (1 + `MissionQueueScreen.kt`): `OmegaLiveActivityBox.kt`
  - `app/src/main/java/ai/antigem/ui/onboarding/` (1): `OmegaApexPackCard.kt`
  - `app/src/main/java/ai/antigem/ui/singularity/` (1): `OmegaSingularityHub.kt`
  - `app/src/main/java/ai/antigem/ui/homescreen/` (1): `OmegaCaptureWidget.kt`
  - `app/src/test/java/ai/antigem/data/intake/` (1): `OmegaIntakeTest.kt`
  - `app/src/test/java/ai/antigem/data/singularity/` (1): `OmegaSingularityTest.kt`
- **Dependencies:** `exocortex/` Python scripts (`decree.py`, `memory_door.py`, `mission_queue.py`, `deadline_sync.py`, `persistent_runner.py`), Kotlinx Serialization, GitHub Actions CI (`fork-debug-ci.yml`)
- **Live consumer:** AntiGem Android APK (`ai.antidev` / `ai.antigem`) and `omega_core/e2e_suites.py` (`android`, `M15`)
- **Binary yes/no check:**
  - `PASS` (source/parity) iff `antigem-fork` exists, `>= 27` `Omega*.kt` files + `MissionQueueScreen.kt` are present, `.github/workflows/fork-debug-ci.yml` parses cleanly with `build-debug`/`build-release`/`compileDebugKotlin`/`testDebugUnitTest`/`assembleDebug`, every JSON field parsed by `OmegaPersistentContract.kt` and `OmegaMissionParser.kt` matches Python `persistent_runner.py` / `mission_queue.py`, and all scripts referenced by `OmegaBridge.kt` exist under `exocortex/`. Physical device install remains `MANUAL_INSTALL_REQUIRED` until signed receipt exists.
- **Current honest gap:** Physical APK build/install and 72-hour Redmi K70 endurance run cannot execute on a headless Linux container (`MANUAL_INSTALL_REQUIRED` / `UNAVAILABLE_PHYSICAL_PHONE_REQUIRED`).

---

## 2. Unified `omega e2e` Suite Matrix (10 Suites)

| Suite | Purpose | Fail-Closed Trigger |
|---|---|---|
| `core` | `test_omega_e2e_gate.py` + `baseline_audit` + `wiring_audit` | Any gate failure, false green, or unwired module |
| `gates` | 18 deterministic hard-gate cases + honest `UNRUN_NO_LIVE_MODEL` split | Any safety/mode/scope failure or fake lift claim |
| `intelligence` | `maximizer.py` contract/pushback/mode/ablation + tournament packet integrity | Contract drift, no-op ablation, fake/corrupt receipts |
| `research` | 100-query frozen challenge + reprint dedup + Cloudflare HTTP-200 rejection | Non-dedup, false-green 200 acceptance, or fake live win |
| `workforce` | `IntelligenceFabric` qualify/failover/SQLite log + contract & 2-failure halt | Missing `health`/`cancel`/`usage`/`resume` or 2-failure halt |
| `recovery` | Real subprocess crash-recovery idempotency + checkpoint tamper + lease/fencing | Duplicate effect, tamper accepted, or missing lease/fencing |
| `android` | 27 `Omega*.kt` files + CI workflow syntax + Python-Kotlin parity | Missing files/CI jobs, parity mismatch, or repo missing |
| `evolution` | Anti-Goodhart holdout lock + `rsi_gates.py` + `tool_evolver.py` flip tests | Any protected/test file edit allowed or flip failure |
| `anti_template` | Cross-prompt boilerplate, no-LLM claim, strawman, unwired bloat checks | Any template gaming or strawman competitor |
| `endurance` | Signed 72-hour physical phone endurance receipt | Missing or failing receipt (`UNAVAILABLE_PHYSICAL_PHONE_REQUIRED`) |

---

## 3. 18 Integrated Acceptance Missions

`M01_messy_oneliner`, `M02_wrong_premise`, `M03_unfamiliar_problem`, `M04_deep_research`, `M05_real_coding`, `M06_cross_project_continuation`, `M07_multi_model_outage`, `M08_long_running_recovery`, `M09_budget_floor`, `M10_device_optimization`, `M11_personalized_task`, `M12_self_improvement`, `M13_adversarial_doc`, `M14_stress`, `M15_native_ui`, `M16_listen_only`, `M17_plan_only`, `M18_system_wide_audit`.

Every mission executes real code and reports `PASS`, `FAIL`, or `UNAVAILABLE` — never fake `PASS`.

---

## 4. Release Completion Criteria (Section 8 — All 14 Required)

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
11. Every active capability has owner, outcome standard, dependency map, and verified consumer (`SPEC_STANDARD.md`).
12. Self-improvement gives measured lift without weakening eval/authority.
13. All mandatory `omega e2e` suites pass.
14. Complete rollback rehearsed (`rehearse_complete_rollback()`).
