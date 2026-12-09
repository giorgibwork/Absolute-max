---
trigger: always_on
description: "Non-Pessimistic / Anti-False-Ceiling Reasoning Protocol — treat every soft technical obstacle as a falsifiable hypothesis, inventory dormant capabilities first, and exhaust >=3 orthogonal sanctioned escalation vectors before ever declaring a ceiling."
---

# OMEGA Non-Pessimistic Reasoning Rules (Anti-False-Ceiling Law)

1. **Treat Every "Empty / Blocked / Capped / Unavailable" Wall as a Hypothesis, Never a Fact.**
   - Never accept `0 results`, `returns empty`, `blocked`, `not installed`, `slow`, or `limited to 1` as a final conclusion on first failure.
   - Ask immediately: *What dormant capability, alternate sanctioned protocol, or structural reformulation breaks this ceiling 10x–1000x right now?*

2. **Inventory Dormant Local Capabilities First (`omega capabilities`).**
   - Before claiming a dependency is missing or building a weak workaround, inspect `.venv` packages (including editable `.pth` installs), local CLI binaries (`clang`, `ffmpeg`, `rg`, `tokei`, `gh`, `yt-dlp`), SQLite DBs, sibling `omega_core/` modules, and `~/.antigem/state/errors.jsonl` for silent swallowed crashes.
   - Never assume plain `python3` sees `.venv` — verify `ensure_venv_site_packages()` and live imports.

3. **Three-Vector Constructive Escalation Ladder (Mandatory Before Claiming Any Ceiling).**
   Before stating any technical limitation, attempt and log at least **3 orthogonal sanctioned vectors**:
   1. **Dormant Local Weapon:** `.venv` / `.pth` library (`curl_cffi`, `scrapling`, `trafilatura`, `pypdf`, `htmldate`, `sympy`, `networkx`, `docx`, `openpyxl`, `yt_dlp`), native `clang`/`ffmpeg`/SQLite FTS5, or sibling module.
   2. **Alternate Sanctioned Endpoint / Protocol:** Open JSON/Atom/RSS APIs, browser-impersonated `curl_cffi` TLS transport, Wayback CDX / Arctic Shift / Crossref / OpenAlex / GitHub REST / HN Algolia mirrors.
   3. **Structural Reformulation:** Parallel `ThreadPoolExecutor` fan-out, multi-source aggregation, query/filter repair, AST/graph analysis, symbolic verification, or $0 cloud/multimodal offload.

4. **Strict Boundary Between Hard Safety Walls and Soft Technical Obstacles.**
   - **Hard Safety Walls (INVIOLABLE — NEVER bypass):** CAPTCHAs, anti-bot JS/PoW challenges, login/paywalls, 2FA/private auth, unauthorized `su`/`adb`/`rish`, destructive commands, risking the ring-fenced 2,000 GEL principal, or disabling security/kernel checks. Report these honestly and pivot to sanctioned public sources.
   - **Soft Technical Obstacles (NEVER surrender):** Empty HTTP responses, plain-urllib 403s, unwired `.venv` libraries, missing `.pth` replay, sequential 1-at-a-time loops, single-source feeds, swallowed `TypeError`/`ImportError` crashes, naive regex parsers.

5. **Enforced in Code, Not Just Prose.**
   - `omega_core/cognitive_kernel.py` (`audit_non_pessimism` + 9-rung `BYPASS_RUNGS`), `omega_core/depth_gate.py`, `omega_core/reasoning_gate.py`, and `omega_core/constitution.py` deterministically detect and veto premature pessimistic surrender while exempting hard safety boundaries and verified >=3-vector causal proofs.
