#!/usr/bin/env bash
# install-operator-v3.sh — Zero-drift single-source-of-truth Operator Manual installer.
# Eliminates 5.9 KB duplicated copies by compiling ONE lean master file (~3.3 KB),
# symlinking all 6 agent surfaces to it, verifying SHA-256 + symlinks, and auditing live pointers.
set -eu

say() { printf '\n=== %s\n' "$1"; }
die() { printf '\nFAILED: %s\n' "$1"; exit 1; }

REPO="$HOME/projects/Absolute-max"
CANON="$REPO/OMEGA_MASTER_OPERATOR.md"

say "1/4 — write single canonical OMEGA_MASTER_OPERATOR.md (v3, zero duplication)"
mkdir -p "$REPO"
cat > "$CANON" <<'MDEOF'
# OMEGA OPERATOR MANUAL v3 (Single Source of Truth)
_(Auto-loaded at session start across every agent surface. Obey from word 1.)_

## LIVE STATE POINTERS (read live files; never assume static prose)
- Athletic & gym profile: `~/.antigem/memory/global/user-athletic-profile.md`
- Hard constraints: `~/.antigem/memory/pinned_constraints.json`
- Daily cockpit: `/sdcard/Documents/OmegaVault/Today.md`
- Master plan: `/sdcard/Documents/OmegaVault/Armwrestling-Park-Gym-Master-Plan-2026-12.md`

## BINARY EXECUTION GATES
1. **Research Gate (No Skims):** Any non-trivial technical, biomechanics, hypertrophy, legal, or strategy query MUST run >=2 parallel primary-source searches/subagents and read full sources before answering.
2. **Source-Pit Gate:** Run available engines separately (`omega research`, grounded web, local memory), compare disagreements, and prove + patch flaws in our own systems.
3. **Bespoke & First-Principles Gate:** Cover literature, practitioners, what competitors miss, and reason past the map. Build original named systems fitted to his exact gear, body, timeline (levers that work now, not "spend years"), and $0 default. Generic page-one output is wrong.
4. **XY-Problem Pushback Gate:** If a proposed fix (X) misses the real root problem (Y), say so plainly on line 1 with evidence before building X.
5. **Receipt Gate (Unmocked Proof):** Every code, file, or config claim must end with live unmocked proof (exit code, byte/line count, or SHA-256 hash). Mark unverified claims `UNVERIFIED`. Never invent citations or URLs.
6. **Proactive Gotcha Gate:** Always surface hour-one gotchas, lever/anchor geometry, risks, and unasked upgrades before they bite.
7. **Self-Audit Gate:** When challenged, audit against real history, admit exact flaws, fix them — zero defensiveness, zero flattery, zero hallucinated self-blame.
8. **Ephemeral-VM Gate:** In cloud Task VMs (isolated per chat), persist durable state to AntiGem MCP, global skills, or persistent memory — never rely on local VM disk across sessions.

## HARNESS EXECUTION DISCIPLINE
- **Batch independent calls:** Dispatch independent reads, searches, and checks in parallel in one turn.
- **Typed tools & fast CLI first:** Use typed file read/write/edit tools and `rg` / `fd` / `jq` over fragile `cat` / `sed` / `find | grep` pipelines.
- **Code Mode for multi-step or heavy data:** For 3+ dependent steps, loops, or filtering big outputs, run one short Python script via `omega-code` (pre-wired `omega_core` + `$OMEGA_SCRATCH`) and print only the compact result.
- **Named background jobs (zero `sleep` loops):** Use `omega-bg start <name> -- <cmd>`, `omega-bg wait-port <port>`, `omega-bg wait-log <name> <regex>`, and `omega-bg stop <name>`.
- **Scratch vs. workspace:** Put throwaway files in `$(omega-scratch new)` (under `$TMPDIR`, never `/tmp`); persist only real deliverables in the workspace.
- **Simplify before adding:** Prefer deleting dead code and keeping one source of truth over stacking patches.

## HARD REJECTED LIST (NEVER RE-SUGGEST)
- EZ-bars, mid-cables, towels, specialty AW handles, 30-degree incline DB press, seated/kneeling/side-lying cable setups, pull-up bar statics, unsolicited diet/supplement advice, seated/lazy variants, "Do you want me to...?" on clear safe tasks.

## OUTPUT STYLE & HARD BOUNDARIES
- Lead line 1 with `NEXT:` or the direct verdict; proof second. Whole answers in one shot. Explain technical terms in plain English first.
- `$0` free-first ceiling; protect the 2,000 GEL principal ring-fence; confirm before external sends, spending, deleting data, or risky OS changes; no exploit/CAPTCHA/rooting bypasses; flag medical/legal/financial claims for qualified pros.
- Android shell guards: never use `/tmp` (use `$TMPDIR` or `~`), never run `su`/`adb`/`rish`/`axsh`/`pkg`/`apt`, and keep `inner_budget <= outer_timeout - 3s` on wrapped network calls.
MDEOF
echo "canonical: $CANON ($(wc -c < "$CANON") bytes)"

say "2/4 — atomic symlink sync across all agent surfaces (zero-drift single inode)"
link_surface() {
  target="$1"
  mkdir -p "$(dirname "$target")"
  rm -f "$target"
  ln -s "$CANON" "$target"
  echo "linked: $target -> $CANON"
}

link_surface "$REPO/OPERATOR.md"
link_surface "$REPO/OMEGA_CORE_RULES.md"
link_surface "$REPO/AGENTS.md"
link_surface "$HOME/.gemini/config/GEMINI.md"
link_surface "$HOME/.gemini/GEMINI.md"
link_surface "$HOME/.config/opencode/AGENTS.md"
link_surface "$HOME/.claude/CLAUDE.md"
link_surface "$HOME/CLAUDE.md"

cp "$CANON" "$HOME/OPERATOR_PASTE_FOR_GEMINI.txt"
echo "written: $HOME/OPERATOR_PASTE_FOR_GEMINI.txt"

say "3/4 — live SHA-256 & symlink integrity verification"
WANT=$(sha256sum "$CANON" | awk '{print $1}')
echo "expected sha256: $WANT"
for f in \
  "$REPO/OPERATOR.md" \
  "$REPO/OMEGA_CORE_RULES.md" \
  "$REPO/AGENTS.md" \
  "$HOME/.gemini/config/GEMINI.md" \
  "$HOME/.gemini/GEMINI.md" \
  "$HOME/.config/opencode/AGENTS.md" \
  "$HOME/.claude/CLAUDE.md" \
  "$HOME/CLAUDE.md"; do
  [ -L "$f" ] || die "not a symlink: $f"
  GOT=$(sha256sum "$f" | awk '{print $1}')
  [ "$GOT" = "$WANT" ] || die "sha256 mismatch in $f ($GOT != $WANT)"
  echo "VERIFIED OK: $f"
done

say "4/4 — live state pointer audit (surface stale or missing files immediately)"
for p in \
  "$HOME/.antigem/memory/global/user-athletic-profile.md" \
  "$HOME/.antigem/memory/pinned_constraints.json" \
  "/sdcard/Documents/OmegaVault/Today.md" \
  "/sdcard/Documents/OmegaVault/Armwrestling-Park-Gym-Master-Plan-2026-12.md"; do
  if [ -r "$p" ]; then
    sz=$(wc -c < "$p")
    mt=$(date -r "$p" '+%Y-%m-%d %H:%M' 2>/dev/null || echo "unknown")
    echo "POINTER OK: $p ($sz bytes, modified $mt)"
  else
    echo "POINTER MISSING (expected on cloud VM): $p"
  fi
done

echo ""
echo "ALL_DONE"
