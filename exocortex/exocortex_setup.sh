#!/bin/bash
# exocortex_setup.sh — the one script that finishes the job.
# Run:  sh /sdcard/Download/exocortex_setup.sh
# (If the browser saved it with spaces: sh "/sdcard/Download/Exocortex Setup.sh")
#
# What it does: self-test -> config skeletons -> mutation gate ->
#               disables the cloud-army cron -> merges feat/exocortex to main -> push.
# Safe to re-run: every step is idempotent.

REPO="$HOME/projects/Absolute-max"

say()  { printf '\n=== [%s/7] %s\n' "$1" "$2"; }
die()  { printf '\nFAILED: %s\n' "$1"; exit 1; }

say 1 "enter repo"
cd "$REPO" || die "repo not found at $REPO (run: ls ~/projects)"
[ -d exocortex ] || die "exocortex/ missing — run first: unzip -o /sdcard/Download/exocortex-build.zip -d ."

say 2 "compile check"
python3 -m py_compile exocortex/*.py || die "py_compile failed — paste this output back"

say 3 "self-test (live checks)"
TMPDIR="$HOME" python3 -I exocortex/selftest.py || die "self-test failed — paste this output back"

say 4 "config skeletons (~/.antigem/omega)"
mkdir -p "$HOME/.antigem/omega/ledger" "$HOME/.antigem/omega/queue" "$HOME/Inbox"
CFG="$HOME/.antigem/omega/exocortex.json"
if [ ! -f "$CFG" ]; then
cat > "$CFG" <<'JSON'
{
  "stages": {
    "gather":  ["kilo/kilo-auto/free", "muse-ember-1.1-free", "ai-studio/gemini-flash-free"],
    "compile": ["muse-ember-1.1-free", "kilo/kilo-auto/free"],
    "build":   ["muse-ember-1.1-free"],
    "synth":   ["agy/gemini-neon"],
    "review":  ["agy/gemini-carbon"]
  },
  "sparing_daily_caps": {"synth": 5, "review": 10},
  "decree_cmd":  "true",
  "gather_cmd":  "true",
  "build_cmd":   "true",
  "verify_cmd":  "TMPDIR=$HOME python3 -I exocortex/selftest.py"
}
JSON
echo "exocortex.json written (stage commands are placeholders until the agent wires real ones)"
else
  echo "exocortex.json already exists — left untouched"
fi
STORES="$HOME/.antigem/omega/stores.json"
if [ ! -f "$STORES" ]; then
cat > "$STORES" <<'JSON'
{
  "dbs": [
    {"path": "~/.antigem/omega/pagegram_store.db", "table": "session_turns_fts",
     "text_col": "text", "meta_col": "path"}
  ],
  "dirs": [
    {"path": "~/chat_handoffs", "glob": "*.md"}
  ]
}
JSON
echo "stores.json written (verify db paths with: python3 exocortex/memory_door.py doctor)"
else
  echo "stores.json already exists — left untouched"
fi

say 5 "mutation gate (the suite must CATCH a seeded break)"
TMPDIR="$HOME" python3 exocortex/mutation_runner.py run --tree . \
  --test "TMPDIR=\$HOME python3 -I exocortex/selftest.py" \
  || die "mutation runner MISSED the break — suite is UNTRUSTED, do not ship"

say 6 "disable the cloud-army cron (ToS/ban risk)"
python3 - <<'PY'
import re
p = ".github/workflows/omega_cloud_army.yml"
try:
    s = open(p, encoding="utf-8").read()
except FileNotFoundError:
    print("workflow not found — nothing to disable")
    raise SystemExit(0)
new = "\n".join(l for l in s.splitlines() if not re.match(r"^\s*(schedule:|- cron:)", l))
if new != s:
    open(p, "w", encoding="utf-8").write(new)
    print("scheduled cron REMOVED (workflow_dispatch kept)")
else:
    print("no schedule block found (already disabled)")
PY

say 7 "commit pending changes, merge feat/exocortex to main and push"
git add -A
git diff --cached --quiet || git commit -m "chore: exocortex fixes from setup run"
git checkout main  || die "cannot checkout main"
git pull           || die "git pull failed"
git merge --no-edit feat/exocortex || die "merge conflict — paste this output back"
git push origin main || die "push failed — check auth/network, then re-run this script"

printf '\nZEBRA_ALL_DONE\n'
printf 'Branch feat/exocortex is merged to main, cron is disabled, self-test passed.\n\n'
printf 'Remaining for the AGY AGENT (paste it exocortex/MASTER-BUILD-PROMPT.md):\n'
printf '  1. verify live model endpoints, fill the real stage commands in exocortex.json\n'
printf '  2. register real memory store paths in stores.json (memory_door.py doctor)\n'
printf '  3. schedule: orchestrator.py run --tier-max 0 at 03:00, mission_queue.py render at 07:00\n'
printf '  4. wire whisper output -> decree.py --voice-file\n'
