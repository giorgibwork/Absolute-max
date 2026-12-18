# OMEGA Module Goal-Standard Generator & Output Judge Rubric (LOCKED)

Use this exact standard whenever writing a description for any module or system tool, and whenever judging whether that module's live output passes.

## How to Generate Every Module Description
1. **Pure-Goal Only (Zero Technical Jargon, Zero Edge-Case Filler):** Never mention internal function names, file paths, HTTP codes, retries, or defensive edge-case boilerplate. Define only the extreme, undeniable real-world outcome the module must produce.
2. **One Unified Standard (No Separate Ceiling Block):** Do not split "baseline" and "ambitious stretch" into separate sections. Bake the 10x–100x standard directly into the single definition so the bar itself is uncompromising.
3. **Judgeable Pass/Fail Anchor:** Open with `"An output only satisfies this module if..."` and include an explicit kill-condition (`"If [mediocre/normal AI behavior happens], the output fails completely."`) so any real output can be ruthlessly graded PASS or FAIL in seconds.
4. **Methodology-Native Ethic:** Every description must enforce first-principles depth, Move-37 non-consensus superiority over page-one defaults, primary-source grounding, zero self-deception, zero wasted motion, `$0` free-first resilience, and strict respect for user constraints and rejected options.

## How to Judge Any Module's Output Against Its Spec
1. Run the module live on a real, non-trivial input (zero mocks).
2. Grade the raw output strictly against its `docs/specs/<module>.md` definition.
3. Default verdict is **FAIL** unless every single sentence of the spec is demonstrably satisfied. Outputs should *rarely* pass on try 1 — list the exact gaps between the live output and the spec, patch the module to close them, and re-run until it passes in 1–2 iterations.
