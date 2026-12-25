"""OMEGA v21 Brain Engine: Multi-Model Tournament, Mission Loop, Playbooks, SIM, CASD,
Held-Out Benchmark Gate, Specialized Branches, Diff Critic, and Dynamic Cheatsheet.
All $0 using Kilo Gateway + OpenCode headless + SQLite FTS5.
"""
from __future__ import annotations

import collections
import contextlib
import concurrent.futures
import json
import os
import re
import sqlite3
import subprocess
import time
import urllib.error
import urllib.request
from .llm_pool import warm_urlopen
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

from .errors import swallow as _swallow
from .gate_c_premise_killer import (
    audit_mechanistic_depth,
    extract_first_json_object,
    run_gate_c_loop,
)

HOME = Path.home()
REPO_ROOT = HOME / "projects" / "Absolute-max"
STATE_DIR = HOME / ".antigem" / "state"
MEM_DIR = HOME / ".antigem" / "memory"

KILO_CHAT_URL = "https://api.kilo.ai/api/gateway/chat/completions"
UA = "omega-v21-brain/1.0"

TOURNAMENT_MODELS = [
    "kilo-auto/free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
]

BRANCH_PROFILES: dict[str, dict[str, Any]] = {
    "coding": {
        "models": ["meta/muse-ember-1.1:free", "kilo-auto/free", "nvidia/nemotron-3.5-lightning:free"],
        "codemode": True,
        "verify": "omega preflight",
    },
    "research": {
        "models": ["nvidia/nemotron-3-ultra-550b-a55b:free", "kilo-auto/free", "opencode/subq-savant-1.4-free"],
        "codemode": False,
        "verify": "omega research-eval",
    },
    "scraping": {
        "models": ["scaledown/toolcall:free", "nvidia/nemotron-3.5-lightning:free", "kilo-auto/free"],
        "codemode": True,
        "verify": "python3 -m py_compile",
    },
}


def run_ironclad_gate(repo_root: Path | str | None = None) -> dict[str, Any]:
    """All local Ironclad layers in one call: Layer-1 prod-shadow mirror,
    Layer-2 wiring audit, Layer-3 blackbox surfaces, Layer-4 state-machine
    liveness, plus the bug-sweep.

    Backs ``omega v21 ironclad``. ``ok`` requires every sub-gate green;
    failures are reported inline, never raised, so the CLI can print one
    JSON verdict. Recursion guard: child unittest layers are spawned with
    ``OMEGA_IRONCLAD_INNER=1`` in their environment, and when
    ``OMEGA_IRONCLAD_INNER=1`` is already set on entry the
    ``test_blackbox_surfaces`` layer is skipped (reported as skipped/ok),
    so ``test_blackbox_surfaces`` calling ``omega v21 ironclad`` never
    recurses infinitely.
    """
    t0 = time.perf_counter()
    root = Path(repo_root) if repo_root else REPO_ROOT
    try:
        from omega_core.wiring_audit import audit_wiring

        wiring = audit_wiring(str(root))
    except Exception as _exc:
        _swallow("v21_ironclad_wiring", _exc, hot=True)
        wiring = {"ok": False, "error": f"{type(_exc).__name__}: {_exc}"}
    try:
        from omega_core.mutation_gate import check_state_machine_liveness

        liveness = check_state_machine_liveness()
    except Exception as _exc:
        _swallow("v21_ironclad_liveness", _exc, hot=True)
        liveness = {"ok": False, "error": f"{type(_exc).__name__}: {_exc}"}
    try:
        from omega_core.bug_sweep import run_bug_sweep

        bug = run_bug_sweep(root)
    except Exception as _exc:
        _swallow("v21_ironclad_bug_sweep", _exc, hot=True)
        bug = {"ok": False, "error": f"{type(_exc).__name__}: {_exc}"}

    def _run_unittest_layer(command: list[str], *, timeout: int) -> dict[str, Any]:
        module = command[3] if len(command) > 3 else ""
        layer_t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                command,
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=timeout,
                env={
                    **os.environ,
                    "OMEGA_IRONCLAD_INNER": "1",
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
            )
            return {
                "ok": proc.returncode == 0,
                "rc": int(proc.returncode),
                "module": module,
                "timeout_s": timeout,
                "stdout_tail": (proc.stdout or "")[-2000:],
                "stderr_tail": (proc.stderr or "")[-2000:],
                "ms": round((time.perf_counter() - layer_t0) * 1000.0, 1),
            }
        except Exception as _exc:
            _swallow("v21_ironclad_layer", _exc, hot=True)
            return {
                "ok": False,
                "rc": None,
                "module": module,
                "timeout_s": timeout,
                "error": f"{type(_exc).__name__}: {_exc}",
                "ms": round((time.perf_counter() - layer_t0) * 1000.0, 1),
            }

    # Layer 1: python3 -m unittest tests.test_prod_shadow -q (timeout=30)
    prod_shadow = _run_unittest_layer(
        ["python3", "-m", "unittest", "tests.test_prod_shadow", "-q"], timeout=30
    )
    if os.environ.get("OMEGA_IRONCLAD_INNER") == "1":
        blackbox_surfaces: dict[str, Any] = {
            "ok": True,
            "skipped": True,
            "reason": "OMEGA_IRONCLAD_INNER=1 recursion guard",
            "rc": 0,
            "module": "tests.test_blackbox_surfaces",
            "timeout_s": 45,
            "stdout_tail": "",
            "stderr_tail": "",
            "ms": 0.0,
        }
    else:
        # Layer 3: python3 -m unittest tests.test_blackbox_surfaces -q (timeout=45)
        blackbox_surfaces = _run_unittest_layer(
            ["python3", "-m", "unittest", "tests.test_blackbox_surfaces", "-q"], timeout=45
        )
    ok = bool(
        wiring.get("ok")
        and liveness.get("ok")
        and bug.get("ok")
        and prod_shadow.get("ok")
        and blackbox_surfaces.get("ok")
    )
    return {
        "ok": ok,
        "wiring_audit": wiring,
        "state_machine_liveness": liveness,
        "bug_sweep": bug,
        "prod_shadow": prod_shadow,
        "blackbox_surfaces": blackbox_surfaces,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


def _kilo_call(prompt: str, model: str = "kilo-auto/free", system: str = "", max_tokens: int = 512, timeout: int = 25) -> dict[str, Any]:
    t0 = time.perf_counter()
    msgs: list[dict[str, str]] = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": prompt})
    body = json.dumps({"model": model, "messages": msgs, "max_tokens": max_tokens}).encode("utf-8")
    req = urllib.request.Request(
        KILO_CHAT_URL,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": UA},
        method="POST",
    )
    try:
        with warm_urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        choice = (data.get("choices") or [{}])[0].get("message") or {}
        text = str(choice.get("content") or choice.get("reasoning") or "").strip()
        return {
            "ok": bool(text),
            "model_requested": model,
            "model_used": str(data.get("model") or model),
            "text": text,
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
    except Exception as exc:
        return {
            "ok": False,
            "model_requested": model,
            "model_used": model,
            "text": "",
            "error": f"{type(exc).__name__}: {exc}",
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }


# --- Original #1: Multi-Model Best-of-N Tournament ---
def run_tournament(prompt: str, models: list[str] | None = None, max_tokens: int = 384, timeout: int = 25) -> dict[str, Any]:
    """Race 3 free Kilo models in parallel and pick the best verified response."""
    chosen = models or list(TOURNAMENT_MODELS)
    t0 = time.perf_counter()
    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(chosen))) as ex:
        futs = [ex.submit(_kilo_call, prompt, m, "", max_tokens, timeout) for m in chosen]
        for f in concurrent.futures.as_completed(futs):
            results.append(f.result())

    passing = [r for r in results if r.get("ok") and r.get("text")]
    if not passing:
        return {"ok": False, "winner": None, "candidates": results, "ms": round((time.perf_counter() - t0) * 1000.0, 1)}

    # Deterministic score: prefer substantive non-empty content + faster latency tiebreak
    def _score(r: dict[str, Any]) -> tuple[int, float]:
        txt = r["text"]
        lines = len([ln for ln in txt.splitlines() if ln.strip()])
        return (min(len(txt), 1200) + lines * 25, -float(r.get("ms") or 99999.0))

    winner = max(passing, key=_score)
    return {
        "ok": True,
        "winner_model": winner["model_used"],
        "winner_text": winner["text"],
        "passed": len(passing),
        "total": len(chosen),
        "candidates": [{"model": r["model_used"], "ok": r["ok"], "ms": r["ms"], "chars": len(r.get("text", ""))} for r in results],
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }


# --- Original #2: Executable `omega mission` Loop ---
def run_mission(goal: str, until_cmd: str, max_steps: int = 3, dry_run: bool = False) -> dict[str, Any]:
    """Goal OS as executable code: check proof cmd, ask free model for repair cmd if failing, re-verify."""
    history: list[dict[str, Any]] = []
    for step in range(1, max_steps + 1):
        chk = subprocess.run(until_cmd, shell=True, cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=30)
        if chk.returncode == 0:
            return {
                "ok": True,
                "goal": goal,
                "steps": step,
                "proof_rc": 0,
                "proof_out": (chk.stdout or chk.stderr).strip()[:300],
                "history": history,
            }
        err_snip = (chk.stderr or chk.stdout).strip()[-400:]
        if dry_run or step == max_steps:
            history.append({"step": step, "proof_rc": chk.returncode, "err": err_snip[:160], "action": "stopped"})
            break
        sim_hits = sim_query(goal, limit=3)
        advice = _kilo_call(
            f"Goal: {goal}\nProof command `{until_cmd}` failed (rc={chk.returncode}):\n{err_snip}\n"
            f"Known failed edits to avoid: {json.dumps(sim_hits)}\n"
            "Return ONE safe non-destructive bash diagnostic or fix command (no rm -rf, no sudo/su/pkg/git push), plain text only.",
            model="kilo-auto/free",
            max_tokens=160,
            timeout=20,
        )
        history.append({"step": step, "proof_rc": chk.returncode, "err": err_snip[:160], "proposed": advice.get("text", "")[:200]})
    return {"ok": False, "goal": goal, "steps": len(history), "history": history}


# --- Original #3: Auto-Learning Playbook Memory (SQLite FTS5) ---
def _playbooks_db() -> sqlite3.Connection:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(STATE_DIR / "playbooks.sqlite"))
    conn.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS playbooks USING fts5(title, domain, steps, proof, created_at)"
    )
    conn.commit()
    return conn


def playbook_save(title: str, domain: str, steps: str, proof: str = "") -> dict[str, Any]:
    """Distill a verified winning sequence (<150 tokens) into FTS5 playbook memory."""
    ts = datetime.now(UTC).isoformat()
    with contextlib.closing(_playbooks_db()) as conn:
        conn.execute(
            "INSERT INTO playbooks (title, domain, steps, proof, created_at) VALUES (?, ?, ?, ?, ?)",
            (title[:160], domain[:40], steps[:900], proof[:240], ts),
        )
        conn.commit()
        total = int(conn.execute("SELECT count(*) FROM playbooks").fetchone()[0])
    return {"ok": True, "total_playbooks": total, "title": title[:160]}


def playbook_search(query: str, limit: int = 5) -> dict[str, Any]:
    tokens = [re.sub(r"[^a-zA-Z0-9_]", "", w) for w in query.split() if len(w) >= 2]
    fts_q = " OR ".join(tokens[:8]) if tokens else "omega"
    with contextlib.closing(_playbooks_db()) as conn:
        rows = conn.execute(
            "SELECT title, domain, steps, proof, created_at FROM playbooks WHERE playbooks MATCH ? LIMIT ?",
            (fts_q, limit),
        ).fetchall()
    return {
        "ok": True,
        "count": len(rows),
        "matches": [
            {"title": r[0], "domain": r[1], "steps": r[2], "proof": r[3], "created_at": r[4]}
            for r in rows
        ],
    }


# --- Upgrade #1: Self-Improvement Memory Ledger (SIM, arXiv:2611.18856) ---
def _sim_db() -> sqlite3.Connection:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(STATE_DIR / "sim_ledger.sqlite"))
    conn.execute(
        """CREATE TABLE IF NOT EXISTS sim_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT, target TEXT, rationale TEXT, predicted TEXT, observed TEXT, status TEXT
        )"""
    )
    conn.commit()
    return conn


def sim_record(target: str, rationale: str, predicted: str, observed: str, status: str = "failed") -> dict[str, Any]:
    ts = datetime.now(UTC).isoformat()
    with contextlib.closing(_sim_db()) as conn:
        conn.execute(
            "INSERT INTO sim_entries (ts, target, rationale, predicted, observed, status) VALUES (?, ?, ?, ?, ?, ?)",
            (ts, target[:160], rationale[:300], predicted[:200], observed[:300], status[:32]),
        )
        conn.commit()
        total = int(conn.execute("SELECT count(*) FROM sim_entries").fetchone()[0])
    return {"ok": True, "total_entries": total, "status": status}


def sim_query(keyword: str = "", limit: int = 5) -> list[dict[str, Any]]:
    with contextlib.closing(_sim_db()) as conn:
        if keyword.strip():
            like = f"%{keyword.strip()}%"
            rows = conn.execute(
                "SELECT ts, target, rationale, predicted, observed, status FROM sim_entries "
                "WHERE target LIKE ? OR rationale LIKE ? OR observed LIKE ? ORDER BY id DESC LIMIT ?",
                (like, like, like, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT ts, target, rationale, predicted, observed, status FROM sim_entries ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [
        {"ts": r[0], "target": r[1], "rationale": r[2], "predicted": r[3], "observed": r[4], "status": r[5]}
        for r in rows
    ]


# --- Upgrade #2: Corpus-Wide Failure Miner (CASD, arXiv:2609.26261) ---
def casd_mine_failures(top_n: int = 5) -> dict[str, Any]:
    """Statistically mine audit_chain.jsonl for top repeating failure modes + concrete hook fixes."""
    audit_p = MEM_DIR / "audit_chain.jsonl"
    if not audit_p.exists():
        return {"ok": True, "scanned": 0, "failures": 0, "top_patterns": []}
    counts: collections.Counter[tuple[str, str]] = collections.Counter()
    scanned = 0
    failed = 0
    for line in audit_p.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        scanned += 1
        try:
            row = json.loads(line)
        except Exception as exc:
            _swallow("casd_parse", exc, hot=True)
            continue
        if not row.get("ok", True) or row.get("err"):
            failed += 1
            tool = str(row.get("tool") or "unknown")
            err = re.sub(r"\d+", "N", str(row.get("err") or "nonzero_exit")[:80]).strip()
            counts[(tool, err)] += 1
    top = [
        {"tool": t, "error_signature": e, "count": c}
        for (t, e), c in counts.most_common(top_n)
    ]
    return {"ok": True, "scanned": scanned, "failures": failed, "top_patterns": top}


# --- Upgrade #3: Held-Out Mini-Benchmark Gate ---
def run_heldout_bench() -> dict[str, Any]:
    """Run frozen deterministic mini-benchmark tasks that every OS upgrade must pass."""
    bench_p = STATE_DIR / "heldout_bench.json"
    default_tasks = [
        {"id": "preflight_syntax", "cmd": f"{HOME}/.local/bin/omega preflight"},
        {"id": "redteam_4of4", "cmd": f"{HOME}/.local/bin/omega redteam"},
        {"id": "codemode_smoke", "cmd": f"printf 'print(42)\\n' | {HOME}/.local/bin/omega codemode run -"},
        {"id": "bridge_syntax", "cmd": f"bash -n {HOME}/start_mcp_bridge.sh"},
        {"id": "heartbeat_syntax", "cmd": f"bash -n {HOME}/tools/omega_v20_heartbeat.sh"},
    ]
    if not bench_p.exists():
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        bench_p.write_text(json.dumps({"tasks": default_tasks}, indent=2), encoding="utf-8")
    tasks = json.loads(bench_p.read_text(encoding="utf-8")).get("tasks", default_tasks)
    results = []
    t0 = time.perf_counter()
    for t in tasks:
        ts = time.perf_counter()
        r = subprocess.run(t["cmd"], shell=True, cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=25)
        results.append({"id": t["id"], "ok": r.returncode == 0, "rc": r.returncode, "ms": round((time.perf_counter() - ts) * 1000.0, 1)})
    passed = sum(1 for x in results if x["ok"])
    return {"ok": passed == len(results), "passed": passed, "total": len(results), "ms": round((time.perf_counter() - t0) * 1000.0, 1), "results": results}


# --- Upgrade #4: Mixture of Specialized Harness Branches ---
def route_specialized_branch(prompt: str, today_iso: str | None = None) -> dict[str, Any]:
    p = prompt.lower()
    if any(k in p for k in ("scrape", "selector", "html", "crawl", "apify", "curl", "dom")):
        branch = "scraping"
    elif any(k in p for k in ("research", "paper", "arxiv", "compare", "benchmark", "strategy", "non-consensus")):
        branch = "research"
    else:
        branch = "coding"
    prof = dict(BRANCH_PROFILES[branch])
    day = today_iso or datetime.now(UTC).strftime("%Y-%m-%d")
    if day > "2026-12-15":
        models = [m for m in prof["models"] if "muse-ember-1.1" not in m]
        if "nvidia/nemotron-3-ultra-550b-a55b:free" not in models:
            models.append("nvidia/nemotron-3-ultra-550b-a55b:free")
        prof["models"] = models
    return {"ok": True, "branch": branch, **prof}


# --- Upgrade #5: Adversarial Diff Critic-Before-Commit ---
def critique_git_diff(objective: str = "Verify correctness and edge cases", model: str = "nvidia/nemotron-3.5-lightning:free", dry_run: bool = False) -> dict[str, Any]:
    """Review staged/unstaged git diff with an independent free Kilo model before committing."""
    r = subprocess.run(["git", "-C", str(REPO_ROOT), "diff", "--staged"], capture_output=True, text=True, timeout=15)
    diff = r.stdout.strip()
    if not diff:
        r2 = subprocess.run(["git", "-C", str(REPO_ROOT), "diff"], capture_output=True, text=True, timeout=15)
        diff = r2.stdout.strip()
    if not diff:
        return {"ok": True, "verdict": "CLEAN_NO_DIFF", "diff_chars": 0}
    if dry_run:
        return {"ok": True, "verdict": "DRY_RUN", "diff_chars": len(diff), "model": model}
    res = _kilo_call(
        f"Objective: {objective}\nReview this git diff strictly for real bugs, syntax/runtime breaks, or security leaks. "
        f"Start with PASS or REVISE, then 1-3 short bullets:\n\n{diff[:6000]}",
        model=model,
        max_tokens=300,
        timeout=25,
    )
    txt = res.get("text", "")
    verdict = "REVISE" if txt.upper().startswith("REVISE") else ("PASS" if res.get("ok") else "ERROR")
    return {"ok": res.get("ok", False), "verdict": verdict, "model": res.get("model_used"), "diff_chars": len(diff), "critique": txt[:800]}


# --- Upgrade #6: Dynamic Test-Time Cheatsheet ---
def cheatsheet_op(conv_id: str, action: str = "get", key: str = "", value: str = "") -> dict[str, Any]:
    cid = re.sub(r"[^a-zA-Z0-9_-]", "", conv_id or "default")[:48] or "default"
    cdir = STATE_DIR / "cheatsheets"
    cdir.mkdir(parents=True, exist_ok=True)
    fp = cdir / f"{cid}.json"
    data = json.loads(fp.read_text(encoding="utf-8")) if fp.exists() else {}
    if action == "set" and key:
        data[key[:80]] = {"value": value[:500], "updated_at": datetime.now(UTC).isoformat()}
        fp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    elif action == "clear":
        data = {}
        if fp.exists():
            fp.unlink()
    return {"ok": True, "conv_id": cid, "count": len(data), "items": data}


# --- Auto One-Shot Extreme Synthesis Pipeline (Profile -> Research -> 3-Model Tournament -> Critic) ---
# Enforces Primary-Source Research Depth Gate (audit_primary_research_depth)
PRIMARY_SOURCE_MARKERS = (
    "doi.org", "pubmed", "ncbi.nlm.nih.gov", "europepmc.org", "arxiv.org",
    "mdpi.com", "sciencedirect", "springer", "nature.com", "gov.uk", ".gov/",
    "github.com", "ieee.org", "taml.", "hsr-journal", "tmfv.com.ua",
    "huggingface.co/papers", "openalex.org", "semanticscholar.org",
    "rfc-editor.org", "ietf.org", "w3.org", "iso.org", "legislation.gov.uk",
    "law.cornell.edu", "eur-lex.europa.eu", "nist.gov", "sec.gov", "who.int",
    "thelancet.com", "bmj.com", "cell.com", "pnas.org", "acm.org", "usenix.org",
    "kernel.org", "docs.python.org", "developer.mozilla.org", "patents.google.com",
)


def audit_primary_research_depth(research_text: str, min_primary: int = 2) -> dict[str, Any]:
    """Count unique primary-source URLs (or fallback markers); reject blog-only output."""
    text = research_text or ""
    urls = sorted({u.rstrip(".,);\"'") for u in re.findall(r"https?://[^\s\"'<>\]]+", text)})
    primary_urls = [u for u in urls if any(m in u.lower() for m in PRIMARY_SOURCE_MARKERS)]
    if primary_urls:
        return {
            "passed": len(primary_urls) >= min_primary,
            "primary_hits": primary_urls[:8],
            "count": len(primary_urls),
        }
    low = text.lower()
    marker_hits = sorted({m for m in PRIMARY_SOURCE_MARKERS if m in low})
    return {
        "passed": len(marker_hits) >= min_primary,
        "primary_hits": marker_hits,
        "count": len(marker_hits),
    }



GENERIC_FLUFF_PHRASES = (
    "consult a professional", "listen to your body", "eat a balanced diet",
    "stay consistent", "results may vary", "everyone is different",
)

PROFILE_ANCHOR_TOKENS = (
    "hook", "poco", "kilo", "apify", "lincolnshire", "georgia", "tbilisi",
    "gel", "100 kg", "100kg", "50/50", "4x", "15k", "15,000", "cable",
    "preacher", "lydia", "dec 15", "dec 22", "$0", "mon/thu", "tue/fri",
    "pronator", "supination", "tendon", "rfd", "omegagate", "antigem",
)


_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "your", "build",
    "make", "best", "most", "want", "need", "about", "how", "what", "plan", "system",
    "engine", "using", "based", "over", "under", "more", "than", "very", "high", "low",
})


def audit_bespoke_specificity(draft: str, profile_text: str = "", goal: str = "") -> dict[str, Any]:
    """Gate B: universal specificity gate across ANY domain (quantitative density + dynamic goal/profile fusion + zero fluff)."""
    text = draft or ""
    low = text.lower()
    prof_low = (profile_text or "").lower()
    quant = re.findall(
        r"\b\d+(?:\.\d+)?\s*(?:%|°|deg|kg|g|mg|ms|us|s|hz|khz|mhz|db|v|a|w|kw|n/mm|nm|bar|psi|rpm|kb|mb|gb|tb|gel|gbp|usd|eur|rir|sets?|reps?|min|h|hrs?|wks?|weeks?)(?!\w)",
        low,
    )
    if len(quant) < 3:
        quant = re.findall(r"\b\d+(?:\.\d+)?\b", low)
    active_anchors = {
        t for t in PROFILE_ANCHOR_TOKENS
        if (not prof_low) or (t in prof_low) or t in ("$0", "poco", "georgia")
    }
    # Dynamically extract domain terms from the active goal so ANY new topic works seamlessly
    for tok in re.findall(r"[a-z0-9_/-]{4,}", (goal or "").lower()):
        if tok not in _STOPWORDS:
            active_anchors.add(tok)
    profile_hits = sorted({t for t in active_anchors if t in low})
    generic_flags = [g for g in GENERIC_FLUFF_PHRASES if g in low]
    passed = (len(quant) >= 3) and (len(profile_hits) >= 2) and (len(generic_flags) == 0)
    return {
        "passed": passed,
        "quant_count": len(quant),
        "profile_hits": profile_hits[:8],
        "generic_flags": generic_flags,
    }


def _oneshot_discover(query: str) -> tuple[str, list[dict[str, Any]]]:
    """Fast in-process multi-index discovery (avoids slow CLI os.execv + crawl hangs)."""
    from omega_core.research import live_discover_multi_index
    hits, idxs = live_discover_multi_index(query, date_sensitive=False, deep_indexes=False)
    # Prioritize primary-source URLs first so noise never crowds out peer-reviewed/official hits
    primary = [h for h in hits if any(m in str(h.get("url", "")).lower() for m in PRIMARY_SOURCE_MARKERS)]
    other = [h for h in hits if h not in primary]
    ordered = (primary + other)[:10]
    lines = [f"[indexes: {', '.join(idxs)}]"]
    for h in ordered:
        lines.append(f"- [{h.get('source', '')}] {h.get('title', '')[:110]} | {h.get('url', '')}")
    return "\n".join(lines), ordered


def run_oneshot_max(goal: str, skip_research: bool = False, max_tokens: int = 700, force_premise_killer: bool = False) -> dict[str, Any]:
    """Automatic 4-stage pipeline:
    1) Load user's GOALS.md + playbooks
    2) Run fast in-process multi-index discovery + Primary-Source Depth Gate (auto-escalates Pass 2 if <2 primary URLs)
    3) Run 3-model Kilo tournament with No-Premature-Downgrade + Primary-Source Depth prompt
    4) Run independent adversarial critic on the winning draft
    """
    t0 = time.perf_counter()
    goals_p = HOME / "projects" / "GOALS.md"
    profile_snip = goals_p.read_text(encoding="utf-8", errors="ignore")[:1800] if goals_p.exists() else ""
    pb_hits = playbook_search(goal, limit=3).get("matches", [])

    research_snip = ""
    research_ok = False
    research_escalated = False
    research_gate: dict[str, Any] = {"passed": False, "primary_hits": [], "count": 0}
    if not skip_research:
        try:
            research_snip, _ = _oneshot_discover(goal[:140])
            research_ok = bool(research_snip.strip())
        except Exception as exc:
            _swallow("oneshot_research", exc, hot=True)

        research_gate = audit_primary_research_depth(research_snip)
        if not research_gate["passed"]:
            research_escalated = True
            esc_query = f"{goal[:95]} doi pubmed arxiv quantitative study"
            try:
                esc_snip, _ = _oneshot_discover(esc_query)
                if esc_snip.strip():
                    research_snip = (research_snip + "\n\n[PRIMARY ESCALATION PASS]\n" + esc_snip)[:3400]
                    research_ok = True
                    research_gate = audit_primary_research_depth(research_snip)
            except Exception as exc:
                _swallow("oneshot_research_escalation", exc, hot=True)

    synth_prompt = (
        f"USER EXTREME GOAL: {goal}\n\n"
        "RULES (NO PREMATURE DOWNGRADE + PRIMARY-SOURCE DEPTH GATE):\n"
        "- Do NOT dismiss or soften the user's ambitious target.\n"
        "- Treat biological/technical/resource limits strictly as engineering constraints to route around safely.\n"
        "- Reject generic SEO blog advice. Extract hard quantitative mechanisms (angles, percentages, force-time windows, benchmarks) from primary studies and elite practitioner data.\n"
        "- MANDATORY OUTER-LOOP FRAME-DESTRUCTION & GROUND-UP ENGINE SYNTHESIS: Do NOT stress-test generic checklists or wrap standard templates. Extract raw low-level primitives (equations, joint angles, force-time thresholds, statutory paragraphs, API/hardware internals) and build a custom ground-up engine fine-tuned to this user.\n"
        "- BESPOKE-SYSTEMS MAXIMALISM (GENERICITY KILL-TEST): Fuse >=3 interlocking constraints from the user profile below (exact hardware/stack, biomechanics, $0 ceiling, deadlines, trilingual edges) into a coupled quantitative system, executable workflow, or adversarial decision tree. If another person could copy-paste your output unchanged, rewrite it.\n"
        "- Maximize analytical complexity and signal density per token. Plain English, exact numbers, zero fluff.\n\n"
        f"USER PROFILE:\n{profile_snip}\n\n"
        f"VERIFIED PLAYBOOKS:\n{json.dumps(pb_hits)[:600]}\n\n"
        f"LIVE MULTI-INDEX RESEARCH (primary_urls={research_gate['count']}):\n{research_snip[:2400]}\n"
    )
    tourn = run_tournament(synth_prompt, max_tokens=max_tokens, timeout=14)
    draft = str(tourn.get("winner_text") or "")

    critique = ""
    if draft:
        crit = _kilo_call(
            f"Attack this plan for hidden flaws, injury/failure risks, missing elite-level edges, or generic fluff. "
            f"Give 3 surgical upgrades in plain English:\n\nGOAL: {goal}\n\nDRAFT:\n{draft[:2500]}",
            model="nvidia/nemotron-3.5-lightning:free",
            max_tokens=220,
            timeout=10,
        )
        critique = str(crit.get("text") or "")

    specificity_gate = audit_bespoke_specificity(draft, profile_snip, goal)
    auto_rewritten = False
    if draft and not specificity_gate["passed"]:
        auto_rewritten = True
        rw = _kilo_call(
            f"GATE B REJECTION — YOUR DRAFT FAILED BESPOKE SPECIFICITY ({json.dumps(specificity_gate)}).\n"
            f"Rewrite to fuse >=3 real constraints from the user profile, remove all generic filler, "
            f"integrate the critic's 3 upgrades, and pack exact quantitative metrics (angles, %, ms, kg, sets/reps, $0 limits).\n\n"
            f"GOAL: {goal}\n\nUSER PROFILE:\n{profile_snip[:1200]}\n\nCRITIC ATTACK:\n{critique[:800]}\n\nREJECTED DRAFT:\n{draft[:1800]}",
            model="nvidia/nemotron-3.5-lightning:free",
            max_tokens=max_tokens,
            timeout=14,
        )
        rw_text = str(rw.get("text") or "").strip()
        if rw_text:
            draft = rw_text
            specificity_gate = audit_bespoke_specificity(draft, profile_snip, goal)

    gate_c_audit = audit_mechanistic_depth(draft)
    gate_c_rewrites = 0
    if draft and (force_premise_killer or not gate_c_audit.passed):
        def _gate_c_critic(prompt_txt: str) -> dict[str, Any]:
            r = _kilo_call(prompt_txt, model="nvidia/nemotron-3.5-lightning:free", max_tokens=220, timeout=12)
            raw = str(r.get("text") or "").strip()
            parsed = extract_first_json_object(raw)
            if parsed is not None:
                return parsed
            return {"kill_frame": not gate_c_audit.passed, "lazy_default": "low_mechanistic_depth", "upgraded_invariant": "enforce_low_level_primitives"}

        def _gate_c_rewrite(cur_draft: str, verdict: dict[str, Any]) -> str:
            rw_c = _kilo_call(
                f"GATE C PREMISE-KILLER REJECTION ({json.dumps(verdict, ensure_ascii=False)}).\n"
                "Delete template fluff and rewrite as a ground-up low-level engine with exact equations, "
                "physical/statutory thresholds, and hardware/profile constraints.\n\n"
                f"GOAL: {goal}\n\nUSER PROFILE:\n{profile_snip[:1000]}\n\nDRAFT:\n{cur_draft[:1800]}",
                model="nvidia/nemotron-3.5-lightning:free",
                max_tokens=max_tokens,
                timeout=14,
            )
            return str(rw_c.get("text") or "").strip() or cur_draft

        gc_res = run_gate_c_loop(
            task=goal,
            initial_draft=draft,
            profile_summary=profile_snip[:600],
            call_critic_fn=_gate_c_critic,
            call_rewrite_fn=_gate_c_rewrite,
            log_path=STATE_DIR / "self_evolve.jsonl",
            max_iters=1,
        )
        draft = gc_res["final_draft"]
        gate_c_rewrites = int(gc_res["rewrites"])
        gate_c_audit = audit_mechanistic_depth(draft)
        if gate_c_rewrites:
            auto_rewritten = True
            specificity_gate = audit_bespoke_specificity(draft, profile_snip, goal)

    return {
        "ok": bool(tourn.get("ok")),
        "goal": goal,
        "research_ran": not skip_research,
        "research_ok": research_ok,
        "research_escalated": research_escalated,
        "research_depth_gate": research_gate,
        "auto_rewritten": auto_rewritten,
        "specificity_gate": specificity_gate,
        "gate_c_mechanistic": {**gate_c_audit.to_dict(), "rewrites": gate_c_rewrites},
        "winner_model": tourn.get("winner_model"),
        "models_passed": f"{tourn.get('passed', 0)}/{tourn.get('total', 0)}",
        "blueprint": draft,
        "adversarial_upgrades": critique,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
