# PROACTIVE-PROTOCOL.md — making "you look" automatic

*Proactivity is not a personality. It is a scheduled job + a standing contract + a point-of-use
log. This file defines all three and where they wire in.*

---

## Machine 0 — The Invisible-Thinking Preamble (the reasoning itself)

Before ANY task, build step, or design answer, the agent writes out — in the output, not just
"internally" — answers to these five questions. Unwritten thinking evaporates; written thinking
is reviewable. This is the mechanical form of "be proactive and reason about things like what's
invisible to the model."

1. **WHAT IS INVISIBLE TO THE EXECUTING MODEL?** — state it cannot see, context that never
   reaches its prompt, tests that pass vacuously, config it assumes is real.
2. **WHAT DID THE USER NEVER SAY BUT IMPLY?** — the constraint behind the words
   ("within my constraints" = don't hurt me; "do everything" = don't make me babysit).
3. **WHAT BREAKS IN SECOND ORDER?** — what does this change make harder, slower, or silently
   wrong later — including for a cold model or a future session?
4. **WHAT WILL FIRST REAL USE DISCOVER?** — the thing the user hits in hour one that the
   builder already knows but didn't say.
5. **WHAT WOULD A HOSTILE REVIEWER ATTACK FIRST?** — name the weakest claim in the work and
   either prove it or downgrade it before they do.

**Output contract:** the answers appear as `PRE-FLIGHT` in any report/spec, and question 4's
answer IS the "unsolicited findings" section. The preamble is cheap (one paragraph) and it is
the difference between an agent that executes instructions and one that sees around them.

**The demonstrated standard** (from 2026-12-12): the user caught "navigation is invisible to a
blind model" — a question-1 insight — after two sessions of agents had reviewed the design
without naming it. The preamble exists to make that insight *default* instead of *rare*.

---

## Machine 1 — The scheduled blind-spot sweep (runs on the phone, weekly)

A standing AntiGem scheduled task (Sundays 05:00, after the Night Shift), fed to the cheapest
free engine (`muse-ember-1.1-free` / `kilo-auto` — this is gather-tier work):

```
SWEEP PROMPT (paste as the scheduled task body):
You are a blind-spot hunter, not a helper. Your ONLY job: find things nobody asked about.

1. Read `python3 exocortex/tools.py --json` output and the last 7 days of
   `claim_ledger.py list --last 100` and the git log.
2. Hunt these gap categories (and any others you can see):
   - DISCOVERABILITY: is any capability invisible to a cold model?
   - TEST HYGIENE: does any test touch live state? any untested failure path?
   - SHIPPING: anything in the tree that never reaches the user (untracked, unpatched)?
   - OBSERVABILITY: any failure mode that exits silently or without a name?
   - RECOVERY: anything that, once broken, stays broken (stuck states, dead queues)?
   - ERROR GUIDANCE: any error a cold model couldn't act on?
   - PROMISE DRIFT: any docstring/doc claim without an implementation or test behind it?
3. For each finding: name it, prove it with a command output, rate it (blocks / friction / cosmetic).
4. Write ALL findings to ~/Inbox/ACTION_QUEUE.md as cards. Findings only — no fixes, no features.
5. If you find ZERO gaps: say so explicitly and list what you checked — a clean sweep must
   still leave a receipt. Silence is a failure.
```

Scheduled command (queue the findings as a mission so the pipeline handles it):
`cd ~/projects/Absolute-max && TMPDIR=$HOME python3 exocortex/decree.py --source sweep \
 --tier 0 "$(cat ~/sweep_prompt.txt)" && python3 exocortex/orchestrator.py run --max-missions 1`

## Machine 2 — The standing contract (makes every agent proactive by default)

Three rules, added to every prompt, handoff, and report format from now on:

1. **UNSOLICITED FINDINGS (mandatory report item):** every agent report — mine, the vault
   session's, the phone agent's — ends with: *"3 things I noticed that you did not ask about."*
   Ordered by importance. If there is truly nothing, the section says so explicitly.
2. **SESSION-START GAP-SCAN:** any session beginning from HANDOFF.md first checks what changed
   since the last session (git log, claim ledger) and leads with anything that looks wrong
   BEFORE taking new instructions.
3. **THE PROMPT-COMPLETION TEST:** after finishing any task, the agent asks itself one question
   before reporting: *"What will the user discover in the first hour of real use that I know
   about right now?"* — and answers it in the report.

## Machine 3 — The friction log (already live; keep using it)

Every surprise in real use gets one line in `~/Inbox/friction.log` (date, what broke, what it
cost). 3 strikes on the same class → it becomes a backlog item. This is where YOUR "things like
this" come from — the tools.py gap arrived exactly this way, one cycle from gap to shipped.

---

## Wiring points (already applied)

- `BUILD-EVERYTHING-PROMPT.md` → report item 7: unsolicited findings (required).
- `HANDOFF.md` → session-start gap-scan rule (required).
- Phone: create `~/sweep_prompt.txt` from the prompt above and schedule the Sunday 05:00 task
  during the wiring session (add to Step 6).

## Why this is the right shape

The tools.py request proved the loop: a gap you named became tested software in one cycle.
These machines make that loop fire on a timer and on every touch — so "have you thought of
everything?" stops being a question about my omniscience (which doesn't exist) and becomes a
question about the sweep's last receipt (which does).
