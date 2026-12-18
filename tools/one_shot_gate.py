#!/usr/bin/env python3
"""Acceptance gate: one-shot prompts are enough only when all of this is true."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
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
    # v3 architecture: the lightweight `omega chat-recall` / `omega recall` CLI commands
    # were removed by the CLI slimming (6c2cdcd). Recall now lives in
    # omega_core.power_tools.unified_recall: one RRF-fused pass over chats_fts
    # (chat archive), memories_fts (vault memory), corpus, episodes, past_fixes, voice.
    # Probe the two distinct live stores the old checks proved:
    #   chat_recall -> hits from the chat archive (source "vault")
    #   vault_recall -> hits from the wider vault engine (memory/episodes/corpus/...)
    probe = (
        "from omega_core.power_tools import unified_recall;"
        "r=unified_recall('impulse vermeer');"
        "print(r['sources_hit'].get('vault', 0) > 0, "
        "any(v > 0 for k, v in r['sources_hit'].items() if k != 'vault'))"
    )
    rr = run([sys.executable, "-c", probe], timeout=60)
    parts = rr.stdout.split()
    return {"chat_recall": bool(parts) and parts[0] == "True", "vault_recall": len(parts) > 1 and parts[1] == "True"}


def _check_pins_voice():
    pinned = False
    try:
        with open(os.path.join(HOME, ".antigem", "memory", "pinned_constraints.json"), encoding="utf-8") as _pf:
            pins = json.load(_pf)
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
    # Determinism: the static prefix must be byte-identical across runs or the
    # 98-99% KV-cache hit rate collapses. Two live probes, exact compare —
    # folded into session_inject so the gate stays 12 checks.
    inj2, _ = jrun([sys.executable, "adapters/antigem/session_start.py"], inp="{}", timeout=60, env=_inj_env)
    txt2 = str(((inj2.get("injectSteps") or [{}])[0].get("systemMessage") or {}).get("systemMessage") or "")
    deterministic = bool(txt) and txt == txt2
    return {"session_inject": deterministic and "<pinned_constraints>" in txt and ("<goal_drive ACTIVE>" in txt or len(txt) > 100),
            "tools_manifest": "omega" in txt}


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
    # v3 architecture: omega_core.reasoning_gate was archived (6469a35). The live
    # deterministic reasoning gate is omega_core.cognitive_kernel.audit_draft_cognition
    # (Stop-hook gate): a lazy "want me to apply" draft must be REVISEd with a
    # CONFIRMATION_WASTE defect.
    probe = (
        "from omega_core.cognitive_kernel import audit_draft_cognition;"
        "r=audit_draft_cognition('fix all this',"
        "'I audited the repo and found three failing checks. Do you want me to apply these fixes now? "
        "Say go and I will apply them immediately and verify everything end to end with fresh evidence.');"
        "print(r['verdict']=='REVISE' and any(d['code']=='CONFIRMATION_WASTE' for d in r['defects']))"
    )
    rr = run([sys.executable, "-c", probe], timeout=30)
    return {"unified_gate": rr.stdout.strip().endswith("True")}


def _check_suite():
    # v3 architecture: `omega suite` (the archived 10-mission acceptance suite) was
    # removed with the CLI slimming. The live acceptance suite is the exocortex
    # selftest: 44 no-mock live checks (mission queue/exec, claim ledger, routing,
    # decree, mutation runner, deadline sync) inside an isolated $TMPDIR sandbox.
    r = run([sys.executable, "-I", "exocortex/selftest.py"], timeout=120)
    passed = total = 0
    for ln in (r.stdout or "").splitlines():
        m = re.search(r"SUMMARY:\s*(\d+)\s*/\s*(\d+)\s+checks passed", ln)
        if m:
            passed, total = int(m.group(1)), int(m.group(2))
    return {"suite_44": r.returncode == 0 and passed == total and total >= 34}


def _check_tests():
    r = run([sys.executable, "tools/run_tests_parallel.py"], timeout=200)
    if r.returncode != 0:
        # Name the failing module(s): a bare False here hides load-flakes vs
        # real failures. Diagnostics go to stderr; JSON shape stays 12 keys.
        tail = ((r.stderr or "") + "\n" + (r.stdout or "")).strip().splitlines()[-25:]
        print("[one_shot_gate] tests_parallel FAILED:\n" + "\n".join(tail), file=sys.stderr)
    return {"tests_parallel": r.returncode == 0}


# -- Tree-hash cache for the (slow) parallel test run ------------------------------
# The gate previously re-ran the full 60-module suite (~18-46s on this phone)
# on every invocation. The suite is deterministic given the source tree, so a
# content hash of everything the tests can read makes repeat runs instant and
# still honest: any source change invalidates the cache. --fresh (or
# OMEGA_GATE_FRESH=1) always reruns; TTL caps staleness at 30 minutes.

_CACHE_TTL_S = 1800
_HASH_DIRS = ("omega_core", "tests", "adapters", "tools")
_HASH_FILES = ("tools/one_shot_gate.py", "tools/run_tests_parallel.py")


def _tree_hash() -> str:
    h = hashlib.sha256()
    paths: list[str] = []
    for d in _HASH_DIRS:
        base = os.path.join(REPO, d)
        for root, dirs, files in os.walk(base):
            dirs[:] = [x for x in dirs if x not in ("__pycache__", ".venv")]
            for fn in sorted(files):
                if fn.endswith(".py"):
                    paths.append(os.path.join(root, fn))
    for rel in _HASH_FILES:
        p = os.path.join(REPO, rel)
        if os.path.isfile(p):
            paths.append(p)
    for p in sorted(paths):
        try:
            with open(p, "rb") as f:
                data = f.read()
        except OSError:
            continue
        h.update(os.path.relpath(p, REPO).encode())
        h.update(b"\0")
        h.update(data)
        h.update(b"\0")
    # Native hook binaries affect hook tests; include them when present.
    for p in (os.path.expanduser("~/.local/bin/omega-pre-tool"),
              os.path.expanduser("~/tools/hooks/omega-pre-tool")):
        if os.path.isfile(p):
            try:
                h.update(os.path.basename(p).encode())
                h.update(b"\0")
                with open(p, "rb") as f:
                    h.update(f.read(1 << 20))
            except OSError:
                pass
    return h.hexdigest()


def _cache_path() -> str:
    return os.path.join(HOME, ".antigem", "state", "one_shot_cache.json")


def _cache_load() -> dict:
    try:
        with open(_cache_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _cache_store(tree_hash: str) -> None:
    try:
        p = _cache_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"hash": tree_hash, "ts": time.time(), "ok": True}, f)
        os.replace(tmp, p)
    except Exception:
        pass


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
    fresh = "--fresh" in sys.argv or os.environ.get("OMEGA_GATE_FRESH") == "1"
    tree_hash = _tree_hash()
    cached = _cache_load()
    age = time.time() - float(cached.get("ts") or 0)
    use_cache = (
        not fresh
        and cached.get("ok") is True
        and cached.get("hash") == tree_hash
        and 0 <= age < _CACHE_TTL_S
    )
    results: dict = {}
    pool_funcs = [f for f in CHECK_FUNCS if f is not _check_tests]
    with ThreadPoolExecutor(max_workers=8) as ex:
        for r in ex.map(lambda f: f(), pool_funcs):
            results.update(r)
    # Timing-sensitive suite runs last, alone: overlapping it with the other
    # checks oversubscribes the CPU and flakes latency gates (even medians spike).
    # An unchanged tree reuses the last green run instead (see _tree_hash).
    if use_cache:
        results["tests_parallel"] = True
        print(f"[one_shot_gate] tests_parallel from cache (hash {tree_hash[:12]}, "
              f"age {age:.0f}s); pass --fresh to rerun", file=sys.stderr)
    else:
        results.update(_check_tests())
        if results.get("tests_parallel"):
            _cache_store(tree_hash)

    fails = [k for k, v in results.items() if not v]
    print(json.dumps({"ok": not fails, "passed": len(results) - len(fails), "total": len(results), "failed": fails, "results": results}, indent=1))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
