# MISSION SUITE — the full Reach program (002–004)

*MISSION-001 (armwrestling) is already specced. These are the rest of the real-world missions
from your own stated goals. They run through the full stack: decree → gather (free swarm) →
synth (sparingly) → Mirror receipts → Tier-1 cards for anything real-world. Fire them all with
the block at the bottom — the Night Shift grinds through them in order.*

Shared protocol (from MISSION-001): **MAXIMIZE ambition + HARD risk register + STOP conditions
+ source receipts + one human tap.** No silent downgrades, no silent risks, no theater.

---

## MISSION-002 — London: the UK relocation file
Domain: relocation · Tier: 0 research / 1 actions · Budget: 3h

**The decree:** build the complete, verified relocation system — get me to the UK correctly,
on the right visa, with no wasted motion.

**Run:** gather from PRIMARY sources only — gov.uk/UKVI pages, official guidance PDFs, official
fee schedules, licensed-adviser registers. Cross-check every fact; the "5 verified facts" from
earlier are seeds, not the deliverable.

**Deliverables:**
1. Visa route decision matrix (which category fits *my* profile, with disqualifiers spelled out).
2. Evidence-chain checklist — every required document, its exact source, and its validity window.
3. Timeline working BACKWARDS from target entry date, with dependency order and slack.
4. Full cost ledger (fees, IHS, maintenance funds) with source links per number.
5. Daily/weekly action cards in the ACTION_QUEUE — the next 5 concrete moves only.

**Hard rails:** this is information, not legal advice — every filing decision gets a Tier-1 card
naming a qualified adviser as the verifier; NEVER fabricate or "stretch" a document; every
claim source-linked to an official domain or marked `UNVERIFIED — DO NOT RELY`.

**Acceptance:** 3/3 on holdout questions against gov.uk sources; zero `UNVERIFIED` items in the
decision matrix; claim receipts attached.

---

## MISSION-003 — Money: the book, the exit, and the risk
Domain: finance · Tier: 0 audit / 1 anything that moves money · Budget: 2h

**The decree:** give me a complete, honest picture of my positions and the cleanest way to hold
or exit them — no hype, no doom, just mechanics.

**Run:** gather from exchange docs, Polymarket docs/terms, and tax-authority guidance for my
jurisdiction(s). Note the earlier Polymarket withdrawal friction as a known issue to solve.

**Deliverables:**
1. Position inventory (from data I provide — the OS never guesses balances).
2. Risk register per venue (custody, counterparty, withdrawal-path friction — the Polymarket
   stuck-cash case is entry #1).
3. Withdrawal/exit mechanics ranked by friction and cost, each step documented at source.
4. One-tap ACTION_QUEUE cards for any real move — nothing transacts without my explicit tap.

**Hard rails:** FINANCIAL — the OS never moves money, signs, or approves on-chain actions
autonomously (Tier-1 minimum, forever); no "guaranteed returns" reasoning; flag tax-reporting
obligations as `ASK A PROFESSIONAL`; refuse any optimization that needs obscured transactions.

**Acceptance:** every number traceable to a document or my own provided data; all venue claims
cited; zero auto-executed financial actions in the ledger.

---

## MISSION-004 — Body: physique system beyond the mat
Domain: physique · Tier: 0 · Budget: 2h

**The decree:** the complete physical optimization system — physique, recovery, nutrition —
built on evidence and my own photos/videos, not influencer noise.

**Run:** gather from sports-science literature (EN/ZH/RU allowed), recovery/sleep research,
evidence-based nutrition sources. Use my training history from Recall + photo/video inputs.

**Deliverables:**
1. Physique tracking pipeline — photo/video analysis with dated deltas (the "every photo of me"
   analysis, systematized).
2. Recovery & sleep protocol matched to the MISSION-001 training load (they must not fight).
3. Nutrition framework — targets and method, no supplement sales pitches; anything
   supplement-shaped needs an evidence grade or it's cut.
4. Integration card: how 001 (sport) and 004 (physique) share load management without
   double-counting volume.

**Hard rails:** health — no extreme deficits, no unverified substances, pain/injury signals
route to the MISSION-001 red-flag stops; medical decisions are Tier-2 (ask a human doctor).

**Acceptance:** protocols cite primary sources; 001/004 integration has no conflicting volume
claims; all body metrics come from my inputs, never estimated.

---

## FIRE EVERYTHING — after the wiring session reports green

Copy this block into AntiGem to enqueue the whole suite (MISSION-001 first):

```sh
cd ~/projects/Absolute-max && \
python3 exocortex/mission_queue.py add "MISSION-001: perfect armwrestling system — execute exocortex/MISSION-001-armwrestling.md" --tier 0 --domain armwrestling --budget-minutes 180 && \
python3 exocortex/mission_queue.py add "MISSION-002: UK relocation file — execute exocortex/MISSION-SUITE.md section 002" --tier 0 --domain relocation --budget-minutes 180 && \
python3 exocortex/mission_queue.py add "MISSION-003: money audit and exit mechanics — execute exocortex/MISSION-SUITE.md section 003" --tier 0 --domain finance --budget-minutes 120 && \
python3 exocortex/mission_queue.py add "MISSION-004: physique system — execute exocortex/MISSION-SUITE.md section 004" --tier 0 --domain physique --budget-minutes 120 && \
python3 exocortex/orchestrator.py run --tier-max 0 --max-missions 4 && echo SUITE_FIRED
```

Expected flow: each mission gathers → builds → verifies → `delivered` with claim receipts;
every real-world step lands as a Tier-1 card in `~/Inbox/ACTION_QUEUE.md` for your one-tap.
Morning briefing shows progress. If the queue takes multiple nights, that's correct — the
Night Shift exists so you don't wait on it.

**Install note:** save this file to the repo first so the missions have their specs on-device:
`cp /sdcard/Download/MISSION-SUITE.md ~/projects/Absolute-max/exocortex/MISSION-SUITE.md`
(the wiring agent's Step 8 git commit will pick it up along with the patch).
