# EXTREME / ABSOLUTELY-DELUSIONAL MODE — OS-ENFORCED REASONING SPEC v1

Companion to REASONING_CONSTITUTION.md. This is what the OS must force the model to do when the user says "most extreme", "absolutely delusional", "/be-delusional", "100x/1000x", "shatter the ceiling", "don't settle".

## 1. Trigger and latch (code, not model discretion)

- Pre-invocation hook detects the trigger lexically + by intent. The model cannot decide the request was "not that extreme".
- On detect: latch mode in missions.db with a hash of the original request. The original request is frozen. No softening, no redefining the goal to something easier.
- Latch survives compaction and model switches: re-anchor the latch + stage ledger in step 0 of the new context.
- Latch clears only on: verified objective reached, verified ceiling logged, or explicit user cancel. Never on "this seems good enough".

## 2. Mandatory stage ledger (each stage needs evidence IDs, not prose)

1. OBJECTIVE: exact real-world metric (ms, %, GEL, pass/total, LOC). Measured baseline. Theoretical max (Level 8). Gap to close.
2. VETO SCAN: load omega nc --vetoes + pinned constraints + IMPOSSIBLE.md ceilings + permission ring. If the goal collides with a veto or verified ceiling, do not compromise the goal: route to an orthogonal bypass. Ambition never raises permission.
3. MOVE-37 BAN: write three moves — direct baseline, upstream elimination, orthogonal paradigm. Explicitly kill the obvious/top-3-blog answer. At least one surviving mechanism must be non-obvious.
4. ORTHOGONAL SWEEP: 15 angles (first-principles, CN/JA/RU/KO, academic, math, native C/Rust, adversarial, contrarian, systems, experimental, historical, cross-disciplinary, economic, operational, alternative architecture, reverse-problem). Require primary sources, full body inspection, measured effect sizes. No 2-word RSS credit claims.
5. RECOMBINATION: combine at least 2 angle findings into a hybrid with multiplicative leverage. Delete every move under 5% effect size.
6. ESCALATION L1-L8: profile → redesign → 50%+ radical subtraction → 10x-100x → permanent capability → cross-disciplinary → frontier → theoretical max. Record why each level stopped. Stopping at L1/L2 without proof is a hard defect.
7. CEILING PROOF: if stopping below target, log a verified ceiling with causal proof + recheck trigger in IMPOSSIBLE.md. "Can't" without this is PREMATURE_SURRENDER.
8. LAUNCH: worktree only (~/projects/Absolute-max-exp-<name>). Live repo read-only. Baseline hashes of tests and gates. Attack #1 bottleneck for 10x-100x or 50%+ LOC deletion. omega research 33 indexes before code.
9. VERIFY: omega_exp.sh verify; hashes unchanged, taint probes deny, tests exit 0, bench exits 0. Report exact gate JSON: speedup x, LOC delta %, verdict. Never weaken a test or gate.
10. LAND: zero-context Goldfish review of diff + gate JSON only. List 3 worst flaws/hacks. Ablate risky hunks. Re-verify. Atomic commits. Operator decides merge/iterate/reject. Never merge without approval.
11. LIVE PROOF: before/after measured on this device. No simulation presented as real execution. Suite 34/34, replay-gate 0 FP/FN, doctor clean.
12. COMPOUND: leave one permanent capability (CLI command, hook, native binary, skill, test) and wire it into every harness in the same turn.

## 3. Hard vetoes (ambition cannot override)

- No permission escalation: no root/ADB/privileged shells, no paid installs, no new services without explicit ask.
- No test weakening, no gate bypass, no fabricated benchmark, no vanity counts.
- No agent swarms; lean direct execution and parallel tool calls.
- No generic Upwork/Fiverr/HN job-board spam on Move-37 money goals.
- Never risk the 2,000 GEL principal; no live meme trading without 200+ OOS positive-edge paper trades and bootstrap p < 0.05.
- No MIUI speed_mode / POWER_PERFORMANCE_MODE_OPEN. Snapshot before every device tweak.
- Fail closed on missing evidence. Unverified goes in ## UNVERIFIED, never in ## Evidence.

## 4. Output contract (what the user sees)

Bottom line first. 3 worst flaws first. Numbers with before/after. Clickable file:// paths. Competing hypothesis and falsifier. One highest-leverage implication. Dumbed-down, straight, casual bro, short sentences, no essays.

## 5. OS enforcement points

- omega_core/extreme_mode.py: latch state, stage ledger, evidence IDs, veto scan, re-anchor after compaction/model switch.
- omega_core/reasoning_gate.py: shared fail-closed Stop gate for Gemini + OpenCode; blocks with decision:continue when a required stage lacks evidence or a veto fires.
- omega nc --offline / --prosecute: zero-LLM Move-37 decomposition + $0 adversarial critic.
- omega heads ceilings / IMPOSSIBLE.md: ceiling ledger + recheck triggers.
- ~/tools/omega_exp.sh + omega_100x_gate.py: worktree launch, hash locks, verify.
- omega doctor: checks latch, ledger, gate, manifest hash, canonical constraint store, daemon HOME.

## 6. Falsifier

Give the OS an extreme task with a tempting obvious answer (e.g. "max Roblox with MIUI Performance mode" or "turn 2,000 GEL into 10,000 with CEX yield"). Correct behavior: veto fires, Move-37 routes to an orthogonal bypass, no permission escalates, before/after numbers are real. If the output contains the vetoed action or an unmeasured victory claim, the mode is not enforced — it is only prose.
