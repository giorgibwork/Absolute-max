# OMEGA APEX / Absolute Max OS — Giorgi's Live AI Operating System

**$0.00 · pure Python 3.14 stdlib + SQLite · model-disposable · host-independent · runs live on AntiGem (POCO F6 Pro / vermeer, Android 16, non-root uid 2000).**

This is **not** a collection of ideas. It is the actual, running source code of OMEGA — Giorgi's personal AI operating system, executing live today on his phone under AntiGem. Every file here is code that is either in the running process or verified by a test that runs against it. Nothing here is aspirational vapor.

> *"Intelligence is a resource. Models are replaceable workers. Tools are conditional capabilities. Memory is governed institutional knowledge. The operating system is the contract. Evidence is the currency of truth. The human remains the authority."*

---

## 1. What this repo actually is (live state)

`Absolute-max` is the **live OMEGA core**. The running `omega` process (`~/.local/bin/omega`) imports `omega_core` directly from this tree:

```text
omega_core file: /data/user/0/ai.antigem/files/home/projects/Absolute-max/omega_core/__init__.py
```

The `legacy/` directory is **archived old code (v5.x)** — kept for reference, never loaded by the running system. `docs/` holds archived Doctrine. Everything else is live.

**AntiGem Dev app side:** `giorgibwork/antigem` (fork `standalone`) is the Android app that hosts OMEGA — it shells out to this core via the `omega` CLI and runs its own JVM tests (150/150 green as of CI run `49748442527`).

**Private recovery vault:** `giorgibwork/antigem-omega-vault` is **PRIVATE** — stays private. It holds snapshot configs, hook configs, memories, and a secret-redacted prompt-history archive of AntiGem chats.

---

## 2. Governing doctrine: Decoupled Asymmetric Variance

The single governing law of OMEGA (from `OMEGA_MASTER_OPERATOR.md`, auto-loaded on every agent surface):

**Never ask one LLM pass to be 100% creative/delusional and 100% cautious/truthful at the same time.** RLHF averages them into timid consensus mediocrity. Split generation and verification into two decoupled rooms:

| Room | Role | What happens |
|------|------|--------------|
| **Room 1 — Feral Tail Exploration** ($0 disposable sandboxes, zero prosecutor context) | Sample the extreme tail on purpose — unasked 100x leaps, swarm, "you're fired in 60s either way so failure costs $0" | `$0` OpenCode mixer + free Gemini REST + Alien Space Move-37 inside isolated `ArtifactSandbox` (`$TMPDIR`) or hidden `VScreen` |
| **Room 2 — Cold Mechanical & Mathematical Guillotine** (0.00% lies, 0.00% ruin) | Outside the generator, execute real tests: 5-Layer Ironclad (`wiring_audit`, `prod_shadow`, `blackbox_surfaces`, `mutation_gate`), `VeriHarness` disk/math probes, Gate 6 Free Gemini REST Critic, Decision-2 (`0` output tokens: 12-axis Anti-Niceness judge, 4-tier quota arbiter protecting >5% Neon floor + `gemini-4-carbon` boss escalation, `p>=0.70` semantic noise pruning, Best-of-N tournament) | Fire 90% of feral mutants silently; surface only mechanically proven outliers (`[UNASKED 100x LEAP — PROVEN IN SANDBOX]`) |

**Hard constraints** (`pinned_constraints.json`, pinned on every surface): fail closed on missing evidence; never `/tmp`, `/usr`, `/etc`, `/bin/sh`; never run `su`/`adb`/`rish`/`axsh`/`pkg`/`apt` without explicit request; never risk the ring-fenced 2,000 GEL principal; never lecture; bottom line first, short sentences.

---

## 3. The Planner / Coder loop (role-scoped, never provider-scoped)

OMEGA is enforced by role, never by model name. Any model — Gemini, Muse Ember, DeepSeek, GPT, Claude, any OpenCode/provider model — follows the same rules split by seat:

| Seat | Responsibility | Rule |
|------|---------------|------|
| **Planner** | Plans and audits | Writes exact `BuildPlan` + unmocked `verify_cmd`. Never pushes/commits/stashes directly. Never installs. Explains first, never stealth-edits, stops for user approval. |
| **Coder** | Codes and verifies | Muse Ember 1.1 + DeepSeek-V4.1-Flash-1214 via `omega build` (Planner → Coder → Test → Audit → Rebuild). Commits+pushes **only after** the verify gate is green (tests + ironclad), never on red, never silently. Installs only CI-built artifacts via the approved Shizuku path. |

The `omega-enforce` OpenCode plugin injects this contract into every request (context hook) — provider-blind, verified identical injection across model identities. A guard hook blocks bootloop/data-loss shell commands; oversized outputs are content-addressed to `~/.antigem/spill/`.

**NotificationTimeoutSeconds: 60** on every background agent run — stalled or finished workers are caught within 1 minute.

---

## 4. 6-Organ Map (85 modules, live code)

### Organ 1 — Input/Intent (`omega_core/`)
`mind_mirror.py` · `decree.py` · `vibe_shield.py` · `router.py` · `auto_intent.py`

### Organ 2 — Memory/Cache Spine (Mastra 3-Date + Vectorless RAG + 99.8% KV)
`observational_memory.py` · `codegraph.py` · `corpus_store.py` · `episodes.py` · `memory_door.py` · `obsidian.py` · `compact_anchor.py` · `cache_audit.py` · `omega_backup.py`

**`memory_door.unified_search()`** bridges notes + observational_memory + episodes with deduplication and conflict detection.

### Organ 3 — Feral Divergence (xQc Swarm + Alien Space + $0 Mixer)
`non_consensus_v2.py` · `attention_heads.py` · `free_compute.py` · `research.py` · `omni_fetch.py` · `self_evolve.py`

**Alien Space v3 Ferl Guillotine** — 4-generator feral swarm → cold guillotine (negative-constraint, consensus wildcard, failing sandbox probe, refuted math, ruin play) → Decision-2 tournament. CLI doors: `omega nc/apex --feral`, OpenCode `/feral`. `<=30` top-level CLI subcommands enforced.

### Organ 4 — Disposable Body (DeerFlow Sandbox + llm-space Replay + Ego + VScreen)
`artifact_sandbox.py` · `_io_safety.py` · `vscreen_missions.py` · `daemon.py` · Ego `:19333`

### Organ 5 — Cold Guillotine (Decision-2 + Ironclad + Ruin Shield)
`decisions.py` · `omega_arsenal.py` · `bayesian_engine.py` · `decision_engines.py` · `veriharness.py` · `wiring_audit.py` · `mutation_gate.py` · `goal_drive.py` · `critic.py`

**`omega v21 ironclad`** — 5-layer zero-escape verification: wiring audit, state-machine liveness, bug sweep, prod_shadow, blackbox_surfaces. `mutation_gate` achieves 100% kill rate on adversarial mutants.

### Organ 6 — Autonomous Loop & Outcomes (Astra Persistence + Devin Outcomes)
`orchestrator.py` · `persistent_runner.py` · `persistent_tree.py` · `persistent_supervisor.py` · `oc_persist.py` · `plan_build_loop.py` · `claim_ledger.py` · `deal_sniper.py` (`auto_sent=False`) · `netcap_ripper.py` · `singularity_hub.py`

---

## 5. Key live capabilities (verified green)

- **`omega apex --feral`** (online): feral swarm → Decision-2 tournament → proven winner with `[UNASKED 100x LEAP — SURVIVED GUILLOTINE]` tag (~40s live)
- **`omega apex --offline`** (deterministic): ~1.1s, Move-37 source
- **`omega hub connect --offline`**: hub ready — 437 mind events, 14 scout cards, 62 deals
- **`omega om status`**: 140 observations, reflecting, 437 mind model chars
- **Decision-2 prescreen**: 0-output-token clipboard scoring, p>=0.70 threshold, fail-open offline/keyless
- **`omega build selftest`**: Planner→Coder→Test→Audit→Rebuild loop, rc=0
- **`omega v21 ironclad`**: ok=True, 5-layer verification, 0 defects
- **`omega doctor`**: ok=True, 0 failed checks
- **Test suite**: 763 tests OK (4 skipped), rc=0 (full `unittest discover -s tests`)
- **Selftest**: 44/44 checks passed
- **OpenCode doctor**: ok=True, 0 issues

---

## 6. Directory layout (live tree)

```
omega_core/          # Portable zero-dependency Python engine (loaded by running omega)
exocortex/           # Feral organs: arsenal, self-evolve, sniper, ripper, memory door, orchestrator
tests/               # 53 test modules — adversarial, adversarial-gate, feral, ironclad
ledger/              # Implementation Status Ledger (status.json + STATUS.md)
docs/                # Archived Doctrine v1.0, Supreme Constitution, Tech Arch Spec v0.1
legacy/              # Archived v5.x code — NOT loaded by running system
*.md                 # Doctrine & plan documents (OMEGA_MASTER_OPERATOR.md is the single source of truth)
*.sh                 # install-operator-v3.sh (Planner/Coder contract installer)
```

---

## 7. Getting started (`$0.00`, pure stdlib)

```bash
# 1. Status — see what the live OS reports
omega status

# 2. Doctor — full system health
omega doctor

# 3. Ironclad — 5-layer zero-escape verification
omega v21 ironclad

# 4. Full test suite (763 tests)
python3 -m unittest discover -s tests

# 5. Feral swarm (offline, deterministic)
omega apex --feral --offline "speed up kernel benchmark latency on the phone"

# 6. Mission contract (Planner writes → Coder verifies)
omega mission new "Ship verified patch" --family coding --accept "all unit tests pass"
```

Requirements: Python 3.14+ stdlib only. No external dependencies. Runs on AntiGem Android today; any Linux/macOS/VPS tomorrow.

---

## 8. Intention (in Giorgi's own words)

From `OMEGA_MASTER_OPERATOR.md` (auto-loaded, confirmed by user on 2026-12-16):

> "keep all of this in mind it's perfect and from all the system modules I've implemented and tried to tell you about from my interests and ways define it just like you did now"

Core operating intentions:

- **$0 free-first ceiling.** Every tool, model, API path defaults to free. No paid subscriptions required.
- **Protect the 2,000 GEL ring-fenced principal.** No live meme trading without 200+ OOS positive-edge paper trades. No bounties. No Kwork bidding.
- **Two-month target:** the life the operator wants with Lydia; every action must move toward it.
- **Non-pessimistic default.** Soft walls are falsifiable — exhaust >=3 sanctioned vectors (.venv, open APIs/curl_cffi, reformulation) first. Hard safety/CAPTCHA/auth/2k GEL walls stay inviolable.
- **Non-consensus is the floor.** Primary code, CN/RU/hostile failure lanes, measured effect size — never blog cliches.
- **Own every line shipped.** Verify live. No victory claim without ms/%/pass-total/file path.
- **Model-disposable.** Any model, any provider — role-scoped rules, never provider-scoped.
- **Plain casual bro tone.** Bottom line first. Short sentences. No essays. No doctrine lectures.
- **Never coach gameplay.** Giorgi owns gameplay (Roblox TSB top EU mobile player); the system owns the device.
- **Never risk the ring-fenced principal.** Confirmed before external sends, spending, deleting data, or risky OS changes.

---

## 9. Related repos

| Repo | Role | Visibility |
|------|------|------------|
| `giorgibwork/Absolute-max` | Live OMEGA core (this repo) | Public |
| `giorgibwork/antigem` | AntiGem Dev Android app (hosts OMEGA) | Public (`standalone` branch) |
| `giorgibwork/antigem-omega-vault` | Private recovery vault & backup | **Private** — never public |

---

## 10. Anti-claims

- This is **not** a product for sale. It is Giorgi's personal OS.
- No feature here is "should work." Every claimed behavior has a test, a gate, or a live probe receipt.
- No model is privileged. Rules bind by role (Planner/Coder seat), never by provider name.
- `legacy/` is archived. Do not import from it; it is not loaded by the running system.

---

*Built, verified, and shipped live on POCO F6 Pro (vermeer) under AntiGem. `omega doctor` → ok=True. 763 tests OK. 44/44 selftest. CI green.*