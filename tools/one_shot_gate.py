#!/data/user/0/ai.antigem/files/usr/bin/python3
"""Acceptance gate: one-shot prompts are enough only when all of this is true."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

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


def _check_doctor():
    d, _ = jrun(["omega", "doctor"], timeout=120)
    return {"doctor_ok": bool(d.get("ok")), "watchdog_live": bool((d.get("checks") or {}).get("frame_watch", {}).get("running"))}


def _check_recalls():
    c, _ = jrun(["omega", "chat-recall", "impulse", "--limit", "2"])
    r, _ = jrun(["omega", "recall", "impulse", "--limit", "2"])
    return {"chat_recall": int(c.get("count") or 0) > 0, "vault_recall": int(((r.get("sources_hit") or {}).get("vault")) or 0) > 0}


def _check_pins_voice():
    pinned = False
    try:
        pins = json.load(open(os.path.join(HOME, ".antigem", "memory", "pinned_constraints.json")))
        pinned = isinstance(pins, list) and len(pins) >= 15
    except Exception:
        pass
    voice_indexed = False
    try:
        con = sqlite3.connect(os.path.join(HOME, ".antigem", "memory", "omega_vault.db"))
        voice_indexed = int(con.execute("select count(*) from chats_fts where heading like 'voice:%'").fetchone()[0]) >= 11
        con.close()
    except Exception:
        pass
    return {"pinned_15": pinned, "voice_indexed": voice_indexed}


def _check_session_inject():
    _inj_env = {**os.environ, "OMEGA_VERBOSE_SESSION": "1"}
    inj, _ = jrun([sys.executable, "adapters/antigem/session_start.py"], inp="{}", timeout=60, env=_inj_env)
    txt = str(((inj.get("injectSteps") or [{}])[0].get("systemMessage") or {}).get("systemMessage") or "")
    return {"session_inject": "<pinned_constraints>" in txt and ("<goal_drive ACTIVE>" in txt or len(txt) > 100), "tools_manifest": "omega" in txt}


def _check_consensus_gate():
    consensus = (
        "## Evidence\n- https://techcrunch.com/2026/01/01/ai-trends\n- https://blog.example.com/best-practices\n"
        "- https://news.example.org/x\n"
        "## Contrarian / Non-Consensus Point\n- Static allowlists ignore undoability; measured gating cuts recovery by 18%.\n"
        "## Falsification Check\n- Fails if any REV3 command returns allow without approval in 20 cases.\n"
        "## UNVERIFIED\n- None\n"
    )
    return {"gate_fails_consensus": run([sys.executable, os.path.join(HOME, "tools", "non_consensus_gate.py"), "-", "--max"], inp=consensus, timeout=30).returncode == 1}


def _check_unified_gate():
    probe = "from omega_core.reasoning_gate import audit; r=audit('t','fix all this','want me to apply these fixes'); print(r['block'])"
    rr = run([sys.executable, "-c", probe], timeout=30)
    return {"unified_gate": rr.stdout.strip().endswith("True")}


def _check_suite():
    s, _ = jrun(["omega", "suite"], timeout=200)
    return {"suite_34": int(s.get("passed") or 0) == 34 and int(s.get("total") or 0) == 34}


def _check_tests():
    return {"tests_parallel": run([sys.executable, "tools/run_tests_parallel.py"], timeout=200).returncode == 0}


CHECK_FUNCS = (
    _check_doctor,
    _check_recalls,
    _check_pins_voice,
    _check_session_inject,
    _check_consensus_gate,
    _check_unified_gate,
    _check_suite,
    _check_tests,
)


def main():
    results: dict = {}
    pool_funcs = [f for f in CHECK_FUNCS if f is not _check_tests]
    with ThreadPoolExecutor(max_workers=8) as ex:
        for r in ex.map(lambda f: f(), pool_funcs):
            results.update(r)
    # Timing-sensitive suite runs last, alone: overlapping it with the other
    # checks oversubscribes the CPU and flakes latency gates (even medians spike).
    results.update(_check_tests())

    fails = [k for k, v in results.items() if not v]
    print(json.dumps({"ok": not fails, "passed": len(results) - len(fails), "total": len(results), "failed": fails, "results": results}, indent=1))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
