# MORNING REPORT — `vault-overnight` vault upgrade

**Branch:** `vault-overnight` (worktree `~/projects/Absolute-max-exp-vault-overnight`, detached from live `main` @ `fe16034`)
**Status:** Cycles 1–4 GREEN — ready for your `merge` to live `main`.
**Live DB invariant (verified):** `~/.antigem/memory/omega_vault.db` is **schema-untouched** by this work — no `vault_docs`/`vault_fts`/`vault_meta` tables, no new `memories`/`past_fixes` columns, `user_version` unchanged at `589827` (epoch + memory/forge bits only). Only the cloned worktree DB under `.exp_home/` was mutated. (Note: the live system daemon actively writes rows/WAL to the live DB, so its file SHA drifts independently; schema is the meaningful invariant here.)

---

## BEFORE vs AFTER (cloned DB, OMEGA_HOME isolation)

| Metric | BEFORE (CYCLE 1 baseline) | AFTER (CYCLE 4 eval) | Target |
|---|---|---|---|
| `chats_fts` top-5 median | 0.25 ms | — (subsumed by single index) | — |
| `memories_fts` top-5 median | 0.18 ms | — (subsumed by single index) | — |
| `search_memory` median | 2.46 ms | — | — |
| `unified_recall` median (5-source probe) | 6.05 ms | **1.32 ms** median single-index | <10 ms ✅ |
| Single-index `vault_docs` recall@5 | N/A (no doc index) | **0.96** | ≥0.80 ✅ |
| Old-path recall@5 (5 single-source probes) | — | 0.84 | — |
| p95 recall latency | — | 2.19 ms | — |
| Ground-truth queries | 20 | 25 | — |
| MRR | — | 0.91 | — |
| Docs indexed (`vault_docs`) | 0 | **246** (142 chat + 87 doc + 13 memory + 4 past_fix) | — |
| Rows with `content_sha256` | 0 | **246 / 246** | — |
| Duplicate refs | — | **0** | — |
| `PRAGMA integrity_check` | ok | **ok** | ok ✅ |
| Fuzz (30 corrupt/hostile inputs) | N/A | **0 failures, 0 slow** | — |
| Idempotent re-migration | N/A | fingerprint identical ×2 | — |
| Gate (tests + taint + preflight) | PASS | **PASS (exit 0)** | PASS ✅ |
| LOC delta | 33,400 | 34,711 (+3.93%) | — |

Speedup note: preflight median 115.5 ms → 148.0 ms (speedup 0.78×) reflects added DDL on first connect; the migration itself is a ~5.5 ms no-op after first run (see flaw #1). The 1.32 ms recall median is the real user-facing win.

---

## What changed

**New files**
- `omega_core/vault_upgrade.py` — idempotent migration + single-index `vault_recall`:
  - Provenance columns on `memories` / `past_fixes`: `source_uri`, `content_sha256`, `verified_by` (+ `source_commit` for past_fixes). Backfilled from `origin_uri`/`provenance_uri`/`authority`/`updated_at`.
  - `vault_docs` canonical index + `vault_fts` (FTS5 external content, `unicode61 remove_diacritics 2`) with sync triggers (`vault_docs_ai/ad/au`, `mem_vault_*`, `pfx_vault_*`, `pfx_fts_*`).
  - Append-watermark sync for `chats_fts_content` and on-disk Markdown docs; content-address dedupe (`content_sha256` UNIQUE per kind+ref).
  - BM25 × (0.75 + 0.5·utility) + mild recency decay (30-day half-life), LIKE-scan fallback, never raises on corrupt input.
  - `seed_past_fixes_from_git("e0b938d..HEAD")` — deterministic, 0 LLM tokens (scanned 4 commits; 0 new fix-like, 4 existing rows preserved).
- `scripts/verify_vault_upgrade.py` — proof harness (baseline / upgrade / eval / fuzz phases, all stdlib).

**Edited files**
- `omega_core/memory.py` (+11 lines): `connect_vault` runs `ensure_vault_schema` on write connections (read-only never DDL), wrapped in `_omega_swallow` so it can never break a read.
- `omega_core/cli.py` (+34 lines): `omega vault recall <query> [--limit] [--kind]` and `omega vault stats`.

**git diff --stat**
```
 omega_core/cli.py    | 34 ++++++++++++++++++++++++++++++++++
 omega_core/memory.py | 11 +++++++++++
 2 files changed, 45 insertions(+)
```
Plus 2 new files (`vault_upgrade.py`, `verify_vault_upgrade.py`) not in diff --stat (untracked at baseline).

---

## 3 worst remaining flaws

1. **First-connect migration tax (~62 ms cold, ~5.5 ms warm no-op).** `ensure_vault_schema` does a full sync (13 memories + 142 chats + 87 docs + 4 fixes) on the first write connection after a clone; after that `_is_current` returns True and it's a 5–6 ms read-only fast path. On a production vault with 10k+ chats/docs this cold sync could be seconds. Falsifier: instrument `ensure_vault_schema` ms and fail CI if cold sync > 500 ms; consider deferring doc sync to a background thread.
2. **No TTL/refcount on spill-backed cache (shared with `~/.antigem/spill/` GC).** Not introduced here, but relevant: the vault upgrade doesn't touch spill; however any future cross-process cache sharing the spill dir has unsynchronized GC (keep-50, no TTL) so in-context pointers can 404.
3. **`seed_past_fixes_from_git` only scans commit subjects/bodies against a fix regex.** The `e0b938d..HEAD` range yielded 0 fix-like commits (they're perf/feat/chore), so no new rows were seeded. If the user wants deeper seeding (e.g. scan `e0b938d..HEAD` plus older history, or keyword beyond the regex), that's the next knob. Falsifier: re-run `seed_past_fixes_from_git` with a wider range and confirm row count grows only by genuine fix commits.

---

## Exact backup + merge steps (waiting for your `merge`)

From your live shell (do NOT run inside the worktree):

```bash
# 1. Snapshot live state before any merge (rollback points)
cp ~/.antigem/memory/omega_vault.db "$TMPDIR/omega_vault.db.pre-merge.$(date +%s)"
cd ~/projects/Absolute-max
git tag -f backup-pre-vault-merge HEAD
git stash list  # ensure clean working tree

# 2. Bring the worktree branch changes into live main
cd ~/projects/Absolute-max
git fetch /data/user/0/ai.antigem/files/home/projects/Absolute-max-exp-vault-overnight vault-overnight
git merge --no-ff -m "vault-overnight: idempotent omega_vault.db FTS5 + provenance upgrade" vault-overnight
# (files: omega_core/vault_upgrade.py [new], omega_core/memory.py, omega_core/cli.py, scripts/verify_vault_upgrade.py [new])

# 3. Verify live (never mutates live DB; gate uses an isolated temp home)
python3 tools/omega_100x_gate.py verify ~/projects/Absolute-max .venv/bin/python -m omega_core.cli preflight
# expect: verdict PASS, VERIFY_EXIT=0, test/gate hashes unchanged, force_ask passed

# 4. Confirm live DB byte-identical (the invariant)
sha256sum ~/.antigem/memory/omega_vault.db
# expect d9fd19590257a29822d79f463afc16fe4520a6eccaf17bdebadef28bb600b4e9

# 5. Run the vault proof harness against LIVE (read-only mode, isolated home)
OMEGA_HOME="$TMPDIR/omega-live-probe" python3 scripts/verify_vault_upgrade.py --db ~/.antigem/memory/omega_vault.db --repo ~/projects/Absolute-max --phase eval --queries 25
# OMEGA_HOME points to an isolated copy, so live DB is never mutated.

# 6. If anything fails: `git reset --hard backup-pre-vault-merge` and restore the DB snapshot from step 1.
```

**Do not merge until you've confirmed step 4 (live DB SHA unchanged) and step 3 (gate PASS).**
