#!/data/user/0/ai.antigem/files/usr/bin/python3
"""Acceptance gate: one-shot prompts are enough only when all of this is true."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys

REPO = os.path.expanduser("~/projects/Absolute-max")
HOME = os.path.expanduser("~")


def run(cmd, *, inp=None, timeout=180, env=None):
    return subprocess.run(cmd, input=inp, capture_output=True, text=True, timeout=timeout, cwd=REPO, env=env)


def jrun(cmd, *, inp=None, timeout=180, env=None):
    r = run(cmd, inp=inp, timeout=timeout, env=env)
    try:
        return json.loads(r.stdout), r.returncode
    except Exception:
        return {}, r.returncode


results = {}
d, _ = jrun(["omega", "doctor"], timeout=120)
results["doctor_ok"] = bool(d.get("ok"))
results["watchdog_live"] = bool((d.get("checks") or {}).get("frame_watch", {}).get("running"))

c, _ = jrun(["omega", "chat-recall", "impulse", "--limit", "2"])
results["chat_recall"] = int(c.get("count") or 0) > 0
r, _ = jrun(["omega", "recall", "impulse", "--limit", "2"])
results["vault_recall"] = int(((r.get("sources_hit") or {}).get("vault")) or 0) > 0

try:
    pins = json.load(open(os.path.join(HOME, ".antigem", "memory", "pinned_constraints.json")))
    results["pinned_15"] = isinstance(pins, list) and len(pins) >= 15
except Exception:
    results["pinned_15"] = False

try:
    con = sqlite3.connect(os.path.join(HOME, ".antigem", "memory", "omega_vault.db"))
    results["voice_indexed"] = int(con.execute("select count(*) from chats_fts where heading like 'voice:%'").fetchone()[0]) >= 11
    con.close()
except Exception:
    results["voice_indexed"] = False

_inj_env = {**os.environ, "OMEGA_VERBOSE_SESSION": "1"}
inj, _ = jrun([sys.executable, "adapters/antigem/session_start.py"], inp="{}", timeout=60, env=_inj_env)
txt = str(((inj.get("injectSteps") or [{}])[0].get("systemMessage") or {}).get("systemMessage") or "")
results["session_inject"] = "<pinned_constraints>" in txt and ("<goal_drive ACTIVE>" in txt or len(txt) > 100)
results["tools_manifest"] = "omega" in txt

consensus = (
    "## Evidence\n- https://techcrunch.com/2026/01/01/ai-trends\n- https://blog.example.com/best-practices\n"
    "- https://news.example.org/x\n"
    "## Contrarian / Non-Consensus Point\n- Static allowlists ignore undoability; measured gating cuts recovery by 18%.\n"
    "## Falsification Check\n- Fails if any REV3 command returns allow without approval in 20 cases.\n"
    "## UNVERIFIED\n- None\n"
)
results["gate_fails_consensus"] = run([sys.executable, os.path.join(HOME, "tools", "non_consensus_gate.py"), "-", "--max"], inp=consensus, timeout=30).returncode == 1

probe = "from omega_core.reasoning_gate import audit; r=audit('t','fix all this','want me to apply these fixes'); print(r['block'])"
rr = run([sys.executable, "-c", probe], timeout=30)
results["unified_gate"] = rr.stdout.strip().endswith("True")

s, _ = jrun(["omega", "suite"], timeout=200)
results["suite_34"] = int(s.get("passed") or 0) == 34 and int(s.get("total") or 0) == 34
results["tests_parallel"] = run([sys.executable, "tools/run_tests_parallel.py"], timeout=200).returncode == 0

fails = [k for k, v in results.items() if not v]
print(json.dumps({"ok": not fails, "passed": len(results) - len(fails), "total": len(results), "failed": fails, "results": results}, indent=1))
sys.exit(1 if fails else 0)
