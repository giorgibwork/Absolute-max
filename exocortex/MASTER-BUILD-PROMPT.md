# MASTER-BUILD-PROMPT.md — paste this into agy / OpenCode on the phone

> Context: the exocortex core (6 stdlib-only modules) was built and self-tested off-device
> (all-green self-test). Your job is DEVICE WIRING ONLY — no new features, no redesigns.

---

You are wiring the **exocortex** package into Absolute-max on this device. The modules are in
`exocortex/`: `claim_ledger.py`, `mutation_runner.py`, `mission_queue.py`, `orchestrator.py`,
`memory_door.py`, `routing.py`, `decree.py`, `selftest.py`. They are stdlib-only Python.

**OMEGA rules for this job:** (1) wiring only — do not modify module internals except to fix a
proven bug, and any such fix must be recorded with `claim_ledger.py run`. (2) Every step below
ends with a real command run and its receipt recorded. (3) If a step fails twice, STOP and write
the diagnosis to `~/Inbox/ACTION_QUEUE.md` — do not improvise.

## Steps

1. **Install.** Copy `exocortex/*.py` into `omega_core/` of the Absolute-max repo. Run
   `TMPDIR=$HOME python3 -I omega_core/selftest.py` — it must print an all-green
   `SUMMARY: N/N checks passed` (or report every delta). Record the receipt.

2. **Config.** Write `~/.antigem/omega/exocortex.json`:
   ```json
   {
     "stages": {
       "gather":  ["kilo/kilo-auto/free", "muse-ember-1.1-free", "ai-studio/gemini-flash-free"],
       "compile": ["muse-ember-1.1-free", "kilo/kilo-auto/free"],
       "build":   ["muse-ember-1.1-free"],
       "synth":   ["agy/gemini-neon"],
       "review":  ["agy/gemini-carbon"]
     },
     "sparing_daily_caps": {"synth": 5, "review": 10},
     "decree_cmd":  "python3 omega_core/decree.py \"{{GOAL}}\"",
     "gather_cmd":  "python3 omega_core/research.py \"{{GOAL}}\" --out /tmp/gather_{{MISSION_ID}}.md",
     "build_cmd":   "python3 omega_core/omo_code.py --task \"{{GOAL}}\" --workdir /tmp/build_{{MISSION_ID}}",
     "verify_cmd":  "python3 -I omega_core/selftest.py && python3 omega_core/mutation_runner.py run --tree . --test 'python3 -I omega_core/selftest.py'"
   }
   ```
   Adjust engine names to what `agy /model` and the Kilo bridge actually expose on this device —
   verify by calling each endpoint once (`routing.py pick <stage>` then a 3-token probe).

3. **Memory stores.** Write `~/.antigem/omega/stores.json` registering the real FTS5 stores
   (pagegram `pagegram_store.db`, corpus, `notes_fts5`) and the `~/chat_handoffs/` + voice
   transcript dirs. Run `python3 omega_core/memory_door.py doctor` and `search "freeze features"`
   as proof. Receipts.

4. **Action queue.** Symlink `~/Inbox/ACTION_QUEUE.md` into the Obsidian vault (`Today.md` links).
   Verify by `mission_queue.py add "wiring smoke" --tier 1` and confirming the card renders.

5. **Night shift schedule.** Schedule: `orchestrator.py run --tier-max 0 --max-missions 3` at
   **03:00 local**, and `mission_queue.py render` at **07:00 local** (use the existing AntiGem
   scheduled-task mechanism). Watchdog: restart-on-crash with the existing omega-bg pattern.

6. **Voice path.** Wire whisper output files to `decree.py --voice-file <txt> --source voice`.
   Test with one real voice note.

7. **Git.** Commit everything as `feat(exocortex): wire mirror + night shift + decree`, push to
   `origin/main`, and tag `pre-exocortex` on the previous commit first.

## Final acceptance (write ALL results to the claim ledger)
- `selftest.py` green on-device.
- `mutation_runner.py run` reports **CAUGHT** on the on-device suite.
- One real Tier-0 mission (from `decree.py`) runs `orchestrator.py` end-to-end to `delivered`
  with a claim receipt attached.
- A Tier-1 card renders in Obsidian.

**Stop condition:** after acceptance — do not add features. The freeze is in effect.
