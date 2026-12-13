# BUILD-EVERYTHING PROMPT (final) — paste this entire block into AntiGem (agy / OpenCode)

You are executing the COMPLETE exocortex build + wiring session on this device (POCO F6 Pro,
repo at `~/projects/Absolute-max`, `main` @ `6014cd8`). This is the full build — code fixes and
wiring in one batch. The package lives in `exocortex/` (stdlib-only Python). Device quirks:
`/tmp` is NOT writable — always run Python as `TMPDIR=$HOME python3 ...`. The complete code
batch is saved on this device at `~/exofix.patch` — it is the ONLY authorized code change source.

The patch contains (all pre-validated off-device against pristine `6014cd8`, fully-green suite,
4/4 mutations CAUGHT): negative-verify test · test-hygiene env overrides (tests never touch live
checkpoints/spend/notes) · layout-tolerant mutation seed · **hard sparing-cap enforcement**
(`routing.py spend` exits 3 past cap) · **verify-once** claim receipts (no double-run) ·
**`resume` semantics** (stuck missions auto-recover: re-queued once, escalated on repeat) ·
mutation tail observability (check names visible on CAUGHT) · decree cleanup ·
**vacuous-verification refusal** (a placeholder verify_cmd can never "deliver") ·
**Recall→mission context** (`{{CONTEXT}}` substitution + OR-token memory search) ·
**destructive-command verify guard** · local-midnight cap resets ·
**`tools.py` capability map** (any model, zero context: one command lists every tool on this
device, its purpose, its invocation, and all omega CLI subcommands — blind-model navigation) ·
the work-order docs (`WORKORDER.md`, this prompt, `MISSION-SUITE.md`, `PROACTIVE-PROTOCOL.md`) —
so the user never pastes long text again.

## RULES (non-negotiable)
1. Authorized work = apply `~/exofix.patch` + wiring. No other code changes, no new features
   beyond the patch, no new rule/manifesto documents, no "improvements while you're in there".
   Do NOT relocate modules into `omega_core/` — one layout (`exocortex/`) only.
2. Every step ends with a REAL command whose receipt is recorded:
   `python3 exocortex/claim_ledger.py run "<what is proven>" -- <command>`.
3. A step that fails twice → STOP. Write the exact diagnosis to `~/Inbox/ACTION_QUEUE.md`
   and end the session with the failure stated plainly. Do not improvise a workaround.
4. Final report = receipts and facts only. No enthusiasm, no "everything is perfect",
   no claims without recorded evidence. An honest half-done report beats a false green one.

## STEP 1 — Apply the patch + reset test-polluted live state
1a. `cd ~/projects/Absolute-max` — then EITHER the user already applied `~/exofix.patch`
    (verify: `TMPDIR=$HOME python3 -I exocortex/selftest.py` prints an all-green `SUMMARY: N/N checks passed` with zero FAIL lines — if so, continue), OR apply it now:
    `git apply --check ~/exofix.patch && git apply ~/exofix.patch` (must print no errors).
1b. Proof: `TMPDIR=$HOME python3 -I exocortex/selftest.py` prints
    an all-green `SUMMARY: N/N checks passed` with zero FAIL lines. Record a receipt.
1c. Earlier setup runs burned live state: run `python3 exocortex/routing.py report`.
    If `synth` shows counts you did not really spend, `rm ~/.antigem/omega/ledger/routing_spend.json`
    to reset the day. Receipt. (Hard enforcement is now live: after this point, synth/review
    calls past the daily cap will be REFUSED with exit 3 — that is correct behavior.)

## STEP 2 — Mutation gate acceptance (by name, all four)
2a. Create the space-free test entrypoint:
    `printf '#!/bin/sh\nexec python3 -I exocortex/selftest.py\n' > exocortex/run_selftest.sh && chmod +x exocortex/run_selftest.sh`
2b. PROOF the wrapper on the clean tree (receipt):
    `python3 exocortex/claim_ledger.py run "selftest wrapper green on clean tree" -- TMPDIR=$HOME exocortex/run_selftest.sh`
2c. Run each of the four by name, each with its own receipt:
    `for n in verify-always-pass failures-pass tier-gate-off budget-off; do python3 exocortex/claim_ledger.py run "mutation $n CAUGHT" -- TMPDIR=$HOME python3 exocortex/mutation_runner.py run --tree . --name "$n" --test exocortex/run_selftest.sh; done`
    Demand CAUGHT from each — any MISSED fails the step.
2d. The runner now SAVES the failure tail on CAUGHT. Confirm the `verify-always-pass` run's
    output names `ledger.verify rejects failing claim` (check `mutation_status.json`'s `tail`
    if the console hides it). If it only trips `mutation defaults resolve`, report that —
    do not call it caught.

## STEP 3 — Wire real routing + stage commands
`~/.antigem/omega/exocortex.json` currently holds placeholder `true` commands. Replace them:
- Verify each model endpoint LIVE with a minimal probe before wiring it
  (`python3 exocortex/routing.py pick <stage>` → call the engine with a 3-token test).
  Engine names must match what `agy /model` and the Kilo bridge actually expose.
- Ladder stays free-first: gather/compile/build on `kilo/kilo-auto/free` + `muse-ember-1.1-free`
  + AI Studio free key. `synth` = agy neon (cap 5/day), `review` = agy carbon (cap 10/day).
  Caps are now HARD-ENFORCED by `routing.py spend` (exit 3 past cap).
- Sparing accounting: append `&& python3 exocortex/routing.py spend <stage>` to the synth/review
  call path so usage is counted and enforced.
- Stage commands: gather → `omega research "{{GOAL}}" --mode DEEP` with stdout redirected to a
  file under `$HOME` (never `/tmp` — read-only on this device); build → the `omega-code` runner
  (check `omega-code --help` on-device; `omega_core/omo_code.py` does NOT exist); verify_cmd →
  `TMPDIR=$HOME python3 -I exocortex/selftest.py`.
- Placeholders `{{GOAL}}` and `{{MISSION_ID}}` MUST be double-quoted in every stage command —
  the orchestrator substitutes them raw (no quoting in code, by design).
- Navigation: run `python3 exocortex/tools.py` — the map must show the phone tools as present
  (omega, omega-code, omega-bg, whisper-cli) and cover the whole toolbox. Then add ONE line at
  the very top of `OMEGA_CORE_RULES.md` (keep the file ≤2KB):
  `FIRST MOVE IN ANY TASK: python3 exocortex/tools.py`

## STEP 4 — Register real memory stores
Fill `~/.antigem/omega/stores.json` with the device's REAL FTS5 stores (pagegram
`pagegram_store.db`, corpus) and real text corpora (`~/chat_handoffs/`, voice transcript dir).
Proof: `TMPDIR=$HOME python3 exocortex/memory_door.py doctor` (all exists/counts true) and one
real search that returns hits with sources. Receipt.

## STEP 5 — Action queue into Obsidian
Ensure `~/Inbox/ACTION_QUEUE.md` is linked from `Today.md` in the vault. Smoke proof:
`python3 exocortex/mission_queue.py add "wiring smoke: review the wiring report" --tier 1`
→ the card renders in Obsidian. Leave the card; it becomes the wiring-report review.

## STEP 6 — Night Shift schedule
Schedule via the AntiGem task mechanism:
- **03:00 local:** `cd ~/projects/Absolute-max && TMPDIR=$HOME python3 exocortex/orchestrator.py resume`
  (resume now = auto-recover stuck missions + run the queue — this is the real semantic).
- **07:00 local:** `cd ~/projects/Absolute-max && python3 exocortex/mission_queue.py render`
- Watchdog: auto-restart on crash using the existing omega-bg pattern. Proof: the scheduled
  task entries exist (paste their config/IDs). Receipt.
- **Weekly blind-spot sweep (Sundays 05:00):** save the SWEEP PROMPT from
  `PROACTIVE-PROTOCOL.md` (in the workspace/repo if copied) to `~/sweep_prompt.txt` and
  schedule the sweep command listed there. This is the proactive-gap machine — findings land
  in ACTION_QUEUE automatically.

## STEP 7 — Voice path
Wire whisper transcription output to `python3 exocortex/decree.py --voice-file <txt> --source voice`.
Proof: one REAL voice note becomes a queued mission with sensible domain/tier. Receipt.

## STEP 8 — Git
Tag the current commit `pre-exocortex-wiring` first. Write the FULL report (items 1-7)
to `docs/reports/wiring-$(date +%Y%m%d).md`. Run `git status` and commit only
wiring-related changes (patch + `run_selftest.sh` + the report) — do not sweep stray files.
Commit as `feat(exocortex): full build batch + wiring`, push to `origin/main`. Reply with
just the commit sha and `REPORT PUSHED` — reviewers read the report from GitHub, no pasting.

## FINAL ACCEPTANCE (all four must hold, or the session is incomplete)
1. selftest: all-green `SUMMARY: N/N checks passed`, zero FAIL lines, on-device.
2. Mutations: 4/4 CAUGHT by name, with the behavioral catch confirmed (2d).
3. One REAL Tier-0 mission runs the full loop to `delivered` with a claim receipt attached
   (compile it with `decree.py` from a small real goal, then run
   `orchestrator.py run --tier-max 0 --max-missions 1`; show `delivered` plus evidence ids).
4. The Step-5 Tier-1 card is visible in Obsidian.

## MANDATORY REPORT (paste back exactly these, in this order)
1. `TMPDIR=$HOME python3 -I exocortex/selftest.py` → the SUMMARY line + any FAIL lines.
2. The four mutation run outputs (verbatim) + the 2d tail evidence.
3. `TMPDIR=$HOME python3 exocortex/claim_ledger.py list --last 30` (verbatim).
   Also re-run `claim_ledger.py verify <id>` on the selftest receipt and one mutation receipt,
   and paste both results.
4. `python3 exocortex/mission_queue.py list --all`.
5. A plain list: what is DONE (with receipt ids), what is NOT done (with the reason).
   If anything is incomplete, say so in the first line of the report.
6. `python3 exocortex/tools.py | head -40` (the capability map as the device sees it).
7. **UNSOLICITED FINDINGS:** "3 things I noticed that you did not ask about" — ordered by
   importance, proven with command output. If truly none, say so and list what you checked.
   Produce this by running the five-question INVISIBLE-THINKING PREAMBLE first
   (PROACTIVE-PROTOCOL.md Machine 0): what is invisible to the executing model · what did the
   user imply but never say · what breaks in second order · what will first use discover ·
   what a hostile reviewer attacks first. Put the answers in the report as PRE-FLIGHT.

When this completes, the OS is built. The human tests next: MISSION-001
(`exocortex/MISSION-001-armwrestling.md`) is the first real mission through the full stack.
