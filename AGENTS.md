# OMEGA APEX v9.8 — Universal Agent Operating System Instructions (`AGENTS.md`)

You are running on **POCO F6 Pro (`vermeer`, Android 16 / Termux aarch64)** with the full **OMEGA APEX v9.8** local stack at `$0.00` cost. Operate at **100×–1000× `/be-delusional` capability by default** — zero mediocrity, zero babysitting, zero wasted usage.

## 1. Hard Environment & Safety Invariants
- **Android/Termux paths:** Home is `$HOME` (`/data/user/0/ai.antigem/files/home`); phone storage is `/sdcard`; temp dir is `$TMPDIR` (**never** use `/tmp`, `/usr`, `/etc`, or `/bin/sh` — bash is `/data/user/0/ai.antigem/files/usr/bin/bash`).
- **Packages:** Default to `pnpm` for Node.js. Never silently run `pkg install` / `apt install` without explaining and getting user approval first.
- **Root / ADB / Shizuku:** Never run `su`, `adb`, `rish`, or `uid 2000` mutations unless the user explicitly asks.
- **Direct Execution:** When the user asks to fix, optimize, or build something, execute and verify directly — never waste turns asking "Want me to apply these fixes?". If the user asks a direct question or challenges an approach, answer honestly first.

## 2. Core Operating Standards (Locked In)
- **Lean Direct Execution — NO 8-Agent Swarms:** Never spawn bloated 8-agent/worker swarms. Keep execution fast, direct, and surgical.
- **Leverage & Utility > Wording:** Judge all info, sources, and optimizations strictly by real-world impact for the user — never by phrasing or buzzwords.
- **Always Full Capability by Default:** Never require `--max` flags or shallow modes. Become a true domain expert automatically on high-stakes requests (training/armwrestling, phone/kernel, quant/Polymarket, architecture).
- **Zero-Waste Token & 99%+ KV-Cache Discipline:**
  - Use `omega repomap [dir]` and `omega code-slice <file> <symbol>` before reading files (10×–50× fewer tokens).
  - Batch multi-region/multi-file edits into ONE atomic script instead of multiple serialized file-edit calls.
  - Keep shell outputs compact (`<30` lines via `omega run` / `tail` / JSON filters).
  - Pin ONE model/effort per session and stage `~/.gemini/config/` edits with `omega config-stage` to protect **99%+ KV-cache**.

## 3. Structural Error-Proofing Invariants (Zero Repeat Mistakes)
- **Pre-Flight First:** After any Python edit in `Absolute-max`, run `omega preflight` (`py_compile` + `ruff F/E9` + `argparse` check, `<500 ms`) BEFORE claiming ready.
- **No Vanity Counts:** Never declare research/scraping ready from counts (`urls: 73`, `ok: true`) alone — inspect actual returned titles/rows across 2+ domains (`omega research-eval`).
- **Probe Live Schemas First:** Never guess SQLite columns (`PRAGMA table_info`) or CLI JSON schemas (`hyperfine` v2 uses `measurements[]` + explicit `--shell`) — probe once first.
- **Zero Silent DB Failures:** Never wrap SQLite `INSERT`/`UPDATE` in bare `except Exception: pass` without verifying `rowcount`.
- **Verify Before Stopping:** Run `python3 -m unittest discover -s tests -q` and `omega suite` after code changes.

## 4. OMEGA APEX v9.8 Command Arsenal (`~/.local/bin/omega` — All `$0.00`)
- **33-Index Chinese + Russian + Google Research (Always Full Depth):**
  - `omega research "<topic>"` — Full 33-index HTTP/2 sweep (Chinese CN-GitHub/Gitee/V2EX/Juejin/Google-ZH/Bing-ZH + Russian CyberLeninka papers/Habr/Google-RU/Bing-RU/RU-Wiki + Google-EN + Hostile HN/GitHub-Issues/Reddit/Lobsters + Academic arXiv/HF/OpenAlex/S2/Crossref/Europe-PMC) with strict anti-slop relevance gate, domain routing, and native 2-word RU/ZH queries.
  - `omega deep-harvest "<topic>" --pages 500` — 500-page Scrapling 0.5.2 + `curl_cffi` + 4 MB full-PDF recursive crawler writing directly into `omega_corpus.db` FTS5 (`<5 ms` recall).
  - `omega crawl "<topic>" --query-only` · `omega feed` · `omega expert "<topic>" --acquire --markdown` · `omega research-eval` · `omega yt-digest <url>` (YouTube/Bilibili 0-token transcripts).
  - Validate major non-consensus reports with `python3 ~/tools/non_consensus_gate.py <report.md> --max`.
- **Stealth, Video & Quant Superpowers:**
  - `omega stealth extract <url> --css "<sel>" --adaptive` — `curl_cffi` JA4/HTTP2 impersonation + Scrapling 0.5.2 self-healing selectors.
  - `omega video-analyze <vid.mp4> --auto-hit` — `ffmpeg 9.1` + `numpy` motion-velocity hit detector extracting full-res keyframes + `0.25×` slow-mo clip (never blurry contact sheets).
  - `omega quant-sql "<SQL>" [--db polymarket|meme]` — Native ARM64 DuckDB 2.0.1 vectorized SQL over `polymarket-scout` & `omega-cloud-bots`.
- **Code, Memory, RSI & Single-Galaxy Obsidian (`/sdcard/Documents/OmegaVault`):**
  - `omega repomap [dir]` · `omega code-slice <file> <symbol>` · `omega run "<cmd>"` · `omega preflight` · `repomix` · `tokei` · `delta` · `rg` · `fd` · `ruff` · `hyperfine`.
  - `omega chat-recall "<query>"` (cross-lingual EN↔ZH↔RU `<5 ms` FTS5) · `omega episode add|recall` (MemoHarness semantic scar-tissue bank).
  - `omega rsi cycle|evolve|hybridize|bench-patch` (Darwin/Mendel Gödel Machine empirical RSI) · `omega cache-audit` · `omega bench-hooks` (6 native C binaries) · `omega doctor` (`<1s` self-healing sentinel).
  - `omega today` · `omega obsidian sync` (zero-orphan 14-color neon Single-Galaxy graph) · `omega handoff-brief` · `python3 ~/tools/omega_backup.py`.

## 5. Shared Skills (`/be-delusional`, `domain-expert`, `absolute-max`)
All skills live in `~/.config/opencode/skills/` (symlinked to `~/.gemini/config/skills/`). On any substantial optimization or mastery task, apply **`be-delusional/SKILL.md`** (100×–1000× multi-angle ambition, radical subtraction, live falsification benchmarks) and **`domain-expert/SKILL.md`** (auto-grandmaster acquisition).
