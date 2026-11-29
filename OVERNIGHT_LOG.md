# OMEGA APEX Overnight Evolution Log
Started: 2026-11-29 ~01:55 local time. Target stop: 06:50.
Branch: main (backup: backup-2026-11-29, commit 4b94707)
Protected paths untouched: ~/.ds-free-api, ~/.config/opencode, ~/.antigem_bridge/opencode, ~/start_permanent_mcp.sh, ~/antigem_mcp.py.

## Baseline (post-5-fixes)
- Tests: 18/18 pass (python3 -m unittest discover -s tests)
- Daemon: v9.5.0-apex, running, env scrubbed
- Native: omega-fast rebuilt+installed, hash 99c0be...
- Hooks: all 5 return valid JSON
- Commit: 4b94707

## Cycle 1 — tmpdir isolation under OMEGA_HOME
- Before: tmpdir = TMPDIR or ~/.antigem/vfs (global, shared)
- After:  when OMEGA_HOME set, tmpdir = $OMEGA_HOME/vfs (isolated)
- Tests: 18/18 pass
- Commit: 46a3965

## Cycle 2 — codegraph stat pre-filter
- Before: re-index re-read every .py + SHA-256
- After:  stat pre-filter skips unchanged files; unchanged re-index ~2.4ms (was ~50ms)
- Tests: 18/18 pass
- Commit: 595e23f

## Cycle 3 — mission list pagination (OFFSET)
- Added offset param to list_missions + --offset CLI flag
- Windowed LIMIT/OFFSET instead of full scan
- Tests: 18/18 pass
- Commit: cb7e9c2

## Cycle 4 — traffic-independent hot-reload
- Before: mtime checked only in socket.timeout branch (starved under load)
- After:  checked at top of loop every 2s regardless of traffic
- Verified: daemon exited under sustained ping flood in 1.51s
- Tests: 18/18 pass
- Commit: 1adb006

## Cycle 5 — lazy JIT constructors
- Before: each ctor opened vault DB read-write + WAL pragma, then closed unused (~1.24ms/turn pair)
- After:  no DB work in ctor; methods already connect lazily
- Benchmark: 300 ctor pairs 0.1ms total (was ~372ms)
- Tests: 18/18 pass
- Commit: 47d3bbe

## Cycle 6 — byte-exact EVO isolation hash (CRLF false-breach fix)
- Before: `run_candidate` hashed live target via text-mode read (newline translation) vs raw bytes on verify -> false ISOLATION BREACH on CRLF/lone-CR files
- After:  single raw-byte read; hash bytes; decode for diff (1 fewer read, parity with after-hash)
- Backup: `backup-2026-11-29-cycle5` at 47d3bbe (pre-cycle6); `omega_core/evo.py.bak`
- Test: added `test_evo_crlf_target_no_false_isolation_breach` -> 19/19 pass
- Bench before -> after (median ms): ctor 0.001->0.001, codegraph re-index 2.223->2.615, mission list 1.107->1.349, code find 1.241->1.537, compile ctx 0.469->0.721, host_res 0.687->0.672 (all within host noise; no systematic regression)
- Risk: very low; LF/UTF-8 diff output unchanged

## Cycle 7 — cache_audit.py hostile-input hardening (9 real fixes)
- Fixes: non-dict rows skipped; `_to_int` tolerant numeric strings; negative token clamp; recursive glob + broken-symlink-safe mtime sort; single-turn grade via overall_pct; SYSTEM_MESSAGE dip cause; zero-token turn prev_type; worst-8 dips sorted by hit rate; single round() before dip compare/output.
- Backup: `omega_core/cache_audit.py.bak`; pre-cycle commit f7b6dad (branch backup-2026-11-29-cycle5 at 47d3bbe)
- Tests: added `test_cache_audit_malformed_and_edge_cases` -> 20/20 pass
- Bench (median ms): ctor 0.001->0.000, codegraph 2.271->1.882, mission list 1.101->0.680, code find 1.473->0.920, compile ctx 0.624->0.616, host_res 0.624->0.613 (no regression)
- Note: cycle6 bench "regressions" were host noise; interleaved A/B (3 pairs) showed evo.py change neutral.

## Cycle 8 — omega_statusline.c non-finite/garbage-number hardening (7 fixes)
- Backup: `native/omega_statusline.c.bak`
- Fixes: `extract_json_num` rejects non-finite (`1e400`) + trailing garbage (`12xyz`) + ferror read check; ctx used_pct bounded; cache denom NaN/negative-guarded + clamped; quota direct % bounded 0-100; remaining_fraction `snprintf` would-be-length guard (no OOB); task_count int-cast bounded to INT_MAX.
- Verified: inf quota -> no `quota:2147483647%`; inf tokens -> no NaN cast; `12xyz` -> 0.0%; normal JSON unchanged (cache:99%, quota:96%).
- Build: clang -O3 -Wall -Wextra -Werror clean; installed to ~/.local/bin; hash match.
- Tests: 20/20 pass; bench no regression.

## Cycle 9 — resident daemon P1/P2 hardening
- Backup: tag `backup-cycle9-pre` (e5922ce) pushed to origin; `daemon.py.bak2`
- P1: SIGTERM closes `srv` -> accept() unblocks instantly (was 1.5s); `stop_daemon` polls up to 2s; restart no longer leaves zero daemons.
- P1: `threading.Semaphore(6)` acquired before accept, released in worker finally -> bounded queued fds, no EMFILE death; EMFILE/ENFILE now `continue` not `break`.
- P2: every exception/bad-frame now sends framed `1\n{"error":...}` (was silent zero bytes -> 4s stall + cold fallback + spurious fork).
- P2: `render_dashboard(paths)` so isolated OMEGA_HOME requests read isolated DB.
- P2: `compact_anchor.maybe_post_compact_message` RMW wrapped in the same `.anchor.json.lock` as post_tool.
- P2: reload fingerprint `(st_mtime_ns, size)` per file (detects `cp -p` restores); socket unlink guarded by live-daemon probe; `shutdown(wait=True, cancel_futures=True)` after socket close.
- Tests: 20/20 pass.

## Cycle 10 — codegraph/memory hostile audit (6 fixes)
- Backup: tag `backup-cycle10-pre`; `codegraph.py.bak`, `memory.py.bak`
- P1: stale ghost symbols on SyntaxError -> delete files/symbol/edge rows BEFORE ast.parse; delete files row on parse failure.
- P1: raw-byte SHA-256 (errors="replace" collapse hid content changes like 0xff vs 0xfe).
- P2: cached read-only connection on CodeGraph, invalidated on index_directory commit.
- P2: limit clamps 1..100 on all codegraph/memory SQL LIMIT binds (no more `LIMIT -1` unlimited).
- P2: grep_history regex `re.error` guard + limit clamp 1..5000.
- P2: telegraphic manifest only records included keys after try_add succeeds.
- Tests: 20/20 pass.
- Bench cycle8 -> cycle10 (median ms): codegraph re-index 2.310->1.473 (-36%), code find 1.160->0.682 (-41%), compile ctx 0.443->0.526 (noise), host_res 0.396->0.468 (noise). No regression.

## Cycle 11 — dream/evo limit clamps
- `list_failure_signatures` / `list_experiments`: `int(limit)` -> `max(1, min(100, ...))` (no `LIMIT -1` unlimited). Backups `.bak`/`.bak2`. 20/20 pass.

## Cycle 12 — critic/mission/forge hostile fixes (10 findings, surgical subset)
- Backups: `critic.py.bak`, `mission.py.bak`, `forge.py.bak`
- critic P1: unverified-victory check no longer bypassed by the word "unverified" in the draft; `_safe_score` guards non-numeric/non-finite LLM scores (was ValueError escape).
- forge P1: bm25 sign fix (`0.75 + 0.5*utility`); LIKE wildcard escaping; limit clamp 0..25; `ON CONFLICT` preserves `deleted` status.
- mission P2: `list_missions` limit 0..100 offset>=0; `add_problem` returns clamped severity.
- Tests: added `test_critic_token_bypass_and_score_guard`, `test_forge_wildcard_and_limit_clamp` -> 22/22 pass.

## Cycle 13 — adapters/router/kernel/mission audits launched (results pending)
- Tag `backup-cycle14-pre` pushed to origin before next edits.

## Cycle 14 — kernel/fabric/adapters hostile P0/P1 hardening
- Backup: tag `backup-cycle14-pre` (2ba8eea) pushed; `.bak` for kernel/fabric/router/4 adapters.
- kernel P0: command aliases (`commandLine|command_line|cmdline|script|shell`) + unknown command-bearing key fail-closed; path aliases (`filePath|file|target|destination|notebook_path`) + all-leaf taint scan; secret scan depth 6->12 & leaf cap 200->2000; ReDoS on rm flag regex bounded; caller_ring clamped R0..R3; unknown tool verbs fail closed.
- Verified repros: `commandLine rm -rf /` -> deny/DESTRUCTIVE; `filePath` secret -> force_ask/PRIVILEGE_CHANGE; depth-7 ghp_ -> deny/SECRET_LEAK; unknown verb -> deny/UNKNOWN_TOOL; ring 999 clamped.
- fabric: `_safe_int` for usage tokens; route rules reordered (deep_arch/orchestrator before security_audit) so "refactor the security code" -> deep_arch; fast_default fallback preserved.
- adapters P1: post_tool/pre_inv non-dict payload -> `{}` rc0; `browser_)\b` -> `browser_)` (browser_open now taints); lowercase `path` alias; stop fullyIdle default True, critic timeout 35s->8s (host kills at 10s), lock errors fail-closed to `{"decision":"stop"}`; session_start DB errors -> `{}`; pre_inv missing transcript -> no fast-skip.
- Tests: 22/22 pass. Bench: all within noise (0 regressions).

## Cycle 15 — router family ranking + CID collision fix
- Backup: `router.py.bak2`
- `infer_task_family`: rank by matched-family count (was first-match -> phone/vermeer won over mcp/gym/visa); "review ... mcp bridge and gym workout visa" now -> os.
- `jit_hydrate_memories`: synonyms appended after real user terms (was inserted at front, evicting user terms from top-5 FTS query).
- `pre_invocation_router`: sanitized CID gets sha256 suffix when it differs from raw (ab, a/b, ab! no longer collide -> 1/3 skip instead of 3/3).
- Tests: 22/22 pass.

## Cycle 16 — native omega_fast.c OOM-safe payload build
- Backup: `native/omega_fast.c.bak2`
- Hook + CLI request builders now track every `buf_append*` return in a `bool ok`; on OOM skip RPC entirely and fall through to lossless Python fallback (was: truncated JSON sent to daemon -> framed error -> unnecessary fallback anyway).
- `append_cwd_field` guarded behind `ok`.
- clang -O3 -Wall -Wextra -Werror clean; installed; 22/22 pass; hooks + dashboard smoke OK.

## Cycle 17 — obsidian/omni/dream/dag hostile fixes
- Backups: `.bak`/`.bak2` for omni/dream/dag/obsidian
- omni: `top_k` clamp 1..1000 (no `LIMIT -1` unlimited)
- dream: `VOLATILE_RX` input cap 2048 chars (was 8.79s ReDoS on 16k input -> <1ms)
- dag: crash-resume resets orphaned RUNNING -> PENDING (was permanent deadlock); `max_workers` guard `max(1,...)`
- obsidian: per-mission get_mission try/except (was aborting whole sync on one bad mission); NULL bounty score `(score or 0.0)`
- Tests: 24/24 (added bavar/rtk/dream regression tests)

## Cycle 18 — bavar/rtk/evo correctness
- Backups: `bavar.py.bak`, `rtk.py.bak`
- bavar: preserve int constants (round(...,2) TypeError fixed); reject keyword args fail-closed; budget abstain applies to any LLM tier (was critical-only)
- rtk: `ERROR_RX` IGNORECASE; keep ALL error lines (was `[:20]` truncation); honor `max_lines<35`; validate `timeout_s>0` + catch TimeoutExpired (rc=-9 + partial output)
- Tests: 24/24 pass
- Bench RPC (daemon warm): raw ping 0.28ms, status 15ms, dashboard 12ms, hook pre 5.5ms, code find 6.6ms (cold fallback was 126-147ms)
- Bench core cycle14 -> cycle18: all within noise.

## Cycle 19 — security regression tests + IPC fuzz
- Added `test_kernel_alias_and_ring_bypass_closed` (4 P0 repros) and `test_hooks_fail_closed_on_malformed_payload` (4 hooks) -> 26/26 pass.
- IPC fuzz (empty/zero-len/huge-len/bad-json/non-dict/unknown-op/bad-omega_home): daemon returned framed errors for all parseable inputs and stayed alive (valid ping after fuzz OK). No hang, no crash, no fd exhaustion.

## Verification — model-sunset migration (original OMEGA task 2)
- Confirmed complete: `gemini-4-argon`, `gemini-3.8-flash`, `orchestrator-g1` appear ONLY in negative filters (`critic.py` FORBIDDEN_MODEL_RX; `fabric.py` SQL LIKE exclusions / DEPRECATED_GEMINI_SLUGS) — never as catalog entries or active routes.
- Active catalog: gemini-4 carbon/neon/hydrogen tiers + gemini-3.5-flash-lite + gemini-pro-orchestrator (all free, no sunset names).

## Cycle 20 — evo anneal budget starvation fix
- Backup: `evo.py.bak3`
- `current_round()` counted REJECTED_PRUNED rows, so 50 zero-change candidates annealed budget to floor 10, freezing all later edits. Now counts only PROPOSED/APPLIED (real edits).
- Tests: 26/26 pass.

## Cycle 21 — omni P3 hardening
- Backup: `omni.py.bak2`
- `ingest_ai_pulse`: httpx ImportError -> structured `{"ok":False,...}` (was uncaught ImportError)
- `read_document`: path-containment check (home / ~/.antigem / TMPDIR roots) blocks `../../etc/passwd` escapes.
- Tests: 26/26 pass.

## Cycle 22 — jury/codegraph/bavar remaining 8 bugs
- Backups: `jury.py.bak`, `codegraph.py.bak2`, `bavar.py.bak2`
- jury: `ok` now requires builder+prosecutor+judge all ok (was judge-only -> false success); gate `TimeoutExpired` -> `gate_passed=False`; unique `tempfile.mkstemp` gate file (was shared `/tmp/omega_jury_<ts>.md` collision).
- codegraph P1: cached RO conn `check_same_thread=False` + `threading.Lock` (was ProgrammingError in daemon's 6-worker pool); qualified callee names (`Engine.run` now traces `Engine().run()`); LIKE wildcard escaping in fallback.
- bavar: non-finite budget -> 0 (no bypass); non-finite calc result -> ValueError (no `= nan` verified evidence).
- Verified: 8 threaded `find_symbol` calls across 4 threads all succeed. Tests: 26/26.
- Bench note: single-run diff flagged 3 "regressions", but 3-pair interleaved A/B showed code find -44% (improved), others +8-12% (host noise). No systematic regression.

## Cycle 23 — ACTUAL Omega research pipeline (online, web-grounded)
- User corrected: must use Omega OS's own research tools, not only generic subagents.
- Ran `omega research "SQLite WAL checkpoint starvation..." --mode STANDARD --web-ground --challenge --corpus-query ...`
  - Result: VERIFIED, 10 indexes hit (arxiv/europe_pmc/github_issues/github_repos/habr_ru/hn_hostile_comments/hn_stories/openalex/qiita/stackoverflow), 5 lanes (practitioner 9, academic 11, primary 5, multilingual 8, hostile 9), 42 URLs discovered, 12 deduped, 12 pages fetched, 13 evidence IDs, 15.2s, 0 errors.
  - Jury ran 3 models (neon-high/carbon-medium/orchestrator-neon), ok:false (upstream token limits — same known DeepSeek issue).
- `omega expert "sqlite WAL checkpoint starvation" --fast` -> playbook forged into memory (`expert/systems_coding`, verified_log, 10 corpus hits, 9 topical).
- Verified current `tune_sqlite` against research findings: journal_mode=wal, synchronous=1(NORMAL), busy_timeout=5000, cache_size=-8000, mmap_size=64MB, temp_store=MEMORY, wal_autocheckpoint=1000 — already well-tuned; no speculative change applied.
- Lesson: use Omega research/expert/critic/crawl/feed for actual research cycles; subagents only for narrow code audits.

## Cycle 24 — Omega research on hook fail-open (online)
- Ran `omega research "Claude Code hook fail-open safety and concurrent PostToolUse state race" --mode FAST --web-ground --challenge`: VERIFIED, 5 indexes, 12 hostile snippets, 20 URLs, 6 pages, 7 evidence IDs.
- Read the Antigravity CLI hook guide from the local corpus (1070 docs). Key findings:
  - Engine expects structured JSON on stdout; non-JSON + exit 0 -> allow, exit 1 -> allow+warn, non-zero -> deny.
  - Default hook subprocess timeout 60s; `SIGTERM` on timeout aborts turn.
  - Deterministic regex interception is the recommended guardrail (matches our kernel design).
  - `cwd` is part of the standard context payload — validates our cycle-1 C-client cwd fix.
- Verified our hooks emit valid JSON on all paths (cycle 14/19 tests) and critic timeout 8s << 60s budget. No change needed.

## Cycle 25 — Omega research on IPC framing
- `omega research "Unix domain socket length-prefixed framing..." --mode FAST --web-ground`: VERIFIED, 4 indexes, 8 hostile snippets, 12 URLs, 6 pages, 7 evidence IDs.
- Our frame design (4-byte BE length prefix, MAX_FRAME 4MB, exact-read loop with EINTR handling, 4s conn timeout, semaphore-bounded concurrency) matches research best practices. No change needed.

## Cycle 26 — native Omega OS workflow (suite + dream + handoff)
- `omega suite`: 10/10 PASS in 146.88ms (success_rate 1.0).
- `omega dream run`: 6 memory edges upserted, codegraph re-index (404 symbols, 6208 edges, 223ms), 0 pruned. `dream failures`: 5 signatures (top: edit_file "target content not found" x3, send_message "recipient parent not found" x1).
- Lesson: use these native workflows each night; they consolidate learnings + keep the codegraph/memory hot.

## Cycle 27 — remaining numeric-input hardening
- Backups: dag.py.bak2, evo.py.bak4, mission.py.bak2
- dag: `max_retries` clamped 0..10 (was unbounded int bind).
- evo: evaluator `score` guarded (non-finite/junk -> 0.0) so a bad callback cannot poison `delta`.
- mission: hypothesis `expected_benefit` via `_safe_float` (junk/non-finite -> 0.5).
- Tests: 26/26 pass.

## Cycle 28 — research-driven sandbox-escape defense (shell credential reads)
- Backups: `kernel.py.bak2`
- Research (Omega online, "sandbox escapes" article from corpus): 4 failure modes; confirmed our kernel already blocks `git show --output` / `git -c fsmonitor` (name-trust allowlist CVE class) via argument inspection.
- Found gap: "read-only" shell commands (`cat /etc/passwd`, `cat ~/.ssh/id_rsa`, `head /etc/shadow`, `cat ~/.mcp_secret`) were `allow` — only the `read_file` tool had taint-sink gating.
- Fix: shell branch now gates sensitive credential/system paths via `TAINT_SINK_RX` + a read-tool path regex -> `force_ask/SPIDES_TAINT` for any caller below R3. Verified: 5 sensitive commands now force_ask; `ls -la`/`git status`/`omega dashboard` unchanged.
- Tests: 26/26 pass.

## Cycle 29 — daemon restart after edits + RPC re-measure
- Daemon hot-reloaded off after cycle28 edits; restarted (pid 25862).
- RPC re-measure under host load avg 7.36 (was 1.25): raw ping 1.24ms (was 0.28), status 41ms (was 15), hook 17ms (was 5.5). Both raw ping and CLI up proportionally -> host contention (research/crawl jobs), not code regression. Will re-measure when load settles.

## Cycle 30 — daemon best-effort write diagnostics + RRF validation
- Backup: `daemon.py.bak3`
- Omega research (RRF k parameter): VERIFIED, 4 indexes; confirmed our `k_rrf=60.0` is the canonical constant + temporal-decay/utility extension is sound. No change.
- AST audit: 58 bare `except→pass` repo-wide, but all inspection-relevant daemon cases are legitimate best-effort paths (audit log, state update, anchor update, socket cleanup). Added stderr diagnostics to the 3 state-write paths so failures are visible without hot-path overhead.
- Tests: 26/26 pass.

## Cycle 31 — durable goal checkpoint (real new capability, not a patch)
- New module: `omega_core/goal_state.py` (load/update/clear/format) with advisory flock + atomic write.
- `compact_anchor.format_anchor_block` now injects the goal block (GOAL/DONE/NEXT/DECISIONS/BENCH/HEAD) verbatim, surviving compaction.
- `rtk.generate_handoff` now includes GOAL/NEXT/DONE in the handoff card.
- CLI: `omega goal [--objective --done --next --decision --bench --head --clear --show]` (+ `--next` replaces, `--done`/`--decision` append-dedup, `--bench` merges).
- Tests: added `test_goal_state_persistence_and_injection` -> 27/27 pass.
- Bench cycle22 -> cycle31: all paths improved (codegraph -42%, code find -22%, compile ctx -23%, host_res -48%); no regression.
- This is the "always have enough context no matter what" feature requested earlier, now implemented and verified.

## Cycle 32 — `omega mission auto` (autonomous mission planner)
- New capability: `omega mission auto <objective> [--family] [--risk] [--fast] [--web]` creates a Mission (via compile_intent), runs Omega research (offline or web-grounded), forges an expert playbook, builds a 4-task crash-resumable DAG (research -> implement -> verify -> commit), and checkpoints the durable goal state.
- Verified: created M-1795923437-de610d with 8 corpus hits, 1 evidence, 4 DAG tasks (research ready), goal checkpointed.
- Tests: 27/27 pass. Suite: 10/10.

## Cycle 33 — live feed ingest + expert skill acquisition
- `omega feed`: 86 items ingested from 8 sources (geeknews, google_ai, habr, hf_papers, lobsters, simon_willison, smol_ai, v2ex), 0 failures, 1092 docs total, 2.24s, 0 LLM tokens.
- `omega expert --acquire "SQLite WAL checkpoint tuning..."`: 5 corpus hits, 4 mem hits, 3 skill hits, 5 topical, skill admitted (`expert/systems_coding`), 14.7s, 0 LLM tokens.
- System capability grew: corpus now 1092 docs, skill forge populated, memory hydrated — all zero-token deterministic.

## Cycle 34 — adaptive memory utility loop (AEL-style continual learning, zero tokens)
- Research: AEL paper ("Evolving Agent Harness in Open-Ended Environments") — agents accumulate experience but never learn which memories to retrieve.
- Omega already had the schema (utility_score, positive_hits, negative_hits) + `record_memory_feedback` (Leto/AdMem), but it was NOT wired into retrieval. Dead code.
- Fix: `compile_context(conv_id=...)` now persists served memory keys to `{conv}.json` state; daemon `_handle_post_tool` credits utility based on turn outcome (positive on success, negative on failure) and clears served keys (credit once). `session_start` passes conv_id.
- Verified end-to-end: utility 0.5 -> 0.6667 on positive, 0.5 on negative; served keys persisted; score feeds back into search ORDER BY.
- Tests: added `test_adaptive_memory_utility_loop` -> 28/28 pass. Suite 10/10.
