# ROUTING-SETUP.md — the absolute best free-first ladder (neon/carbon sparing)

*Principle: free engines do the volume; expensive engines are called ONLY at two
marked gates and are capped mechanically per day. "Sparingly" is enforced in code
(`routing.py spend`), not in willpower.*

## The ladder (verified against your stack as of the transcript)

| Stage | Order | Notes |
|---|---|---|
| **gather** (scrape, chunk, filter, summarize pages) | 1. `kilo/kilo-auto/free` 2. `muse-ember-1.1-free` 3. AI Studio free-tier Gemini key | Volume work. Whatever is free and alive. Never deep models here. |
| **compile** (decree → mission spec) | 1. `muse-ember-1.1-free` 2. `kilo/kilo-auto/free` | Small, fast. Rule heuristics in `decree.py` cover most cases without any model. |
| **build** (code generation) | 1. `muse-ember-1.1-free` | Ember handled real code in your tests; keep deep models out of iteration loops. |
| **synth** (final synthesis / big decisions) | `agy/gemini-neon` — **SPARING, cap 5/day** | One call at the END of a mission, after free engines did the work. |
| **review** (hostile P0 review) | `agy/gemini-carbon` — **SPARING, cap 10/day** | Only on merges with real risk. Fresh context, small prompt. |

## Hard rules
1. **Never** use finite-credit pools (NVIDIA NIM's 1,000 credits) or capped pools
   (OpenRouter 50/day) as a primary — they are overflow only.
2. Agy Google AI Pro quota = your paid battery. It powers **synth/review gates only**.
   The free tier runs the night shift.
3. When a free engine dies (it will — 0/40 public SearXNG nodes taught this), the ladder
   falls through; if all fall through, the mission **escalates** — it never silently
   degrades to a worse engine mid-mission without a note.
4. Log every call (`routing.py spend`) so "sparingly" has receipts.

## What to verify on-device (I can't see live endpoints)
- Exact model IDs exposed by `agy /model` and the Kilo bridge today.
- That `muse-ember-1.1-free` is still free and not capped.
- Your AI Studio free key quota. Adjust the ladder JSON accordingly — names in
  `exocortex.json` are config, not code.
