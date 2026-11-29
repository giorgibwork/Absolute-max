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
