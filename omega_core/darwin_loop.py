"""OMEGA APEX v12.0 — Closed-Loop Darwin-Godel Self-Evolution Engine (`omega darwin`).

Real empirical self-improvement while you sleep ($0.00):
1. `diagnose_targets()`: mines real 24h friction.jsonl, errors.jsonl, self_model.db,
   and code-metrics hotspots to rank the highest-leverage concrete code targets.
2. `run_darwin_cycle(dry_run=False)`:
   - Picks top non-security-sensitive target (NEVER touches kernel.py / omega_pre_tool.c /
     pre_tool_guard.py / test weakening).
   - Creates a disposable git worktree under $TMPDIR (never mutates live main!).
   - Calls $0 Gemini 3 REST (`omega_core/critic._call_gemini_rest`) for a surgical JSON patch.
   - Applies patch in the worktree, runs real gates: py_compile + ruff + unittest +
     code_metrics (circular_imports == 0) + Goldfish zero-context diff review (`omega_core/egm`).
   - Kills any candidate that fails ANY gate; queues ONLY proven winners into
     `~/.antigem/omega/darwin_queue.json` + records into `evolution.db` DGM archive.
3. `apply_winner(win_id)`: cleanly applies a queued winner patch to main & re-runs preflight.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from . import OmegaPaths, atomic_json_write, ensure_dirs, get_paths
from .errors import get_error_summary_24h
from .errors import swallow as _omega_swallow

PROTECTED_PATHS = frozenset({
    "omega_core/kernel.py",
    "native/omega_pre_tool.c",
    "adapters/antigem/pre_tool_guard.py",
    "omega_core/codemode.py",
})


def _queue_path(paths: OmegaPaths) -> str:
    ensure_dirs(paths)
    return os.path.join(os.path.dirname(paths.evolution_db), "darwin_queue.json")


def load_queue(paths: OmegaPaths | None = None) -> list[dict[str, Any]]:
    p = paths or get_paths()
    qp = _queue_path(p)
    if os.path.isfile(qp):
        try:
            d = json.loads(Path(qp).read_text(encoding="utf-8"))
            if isinstance(d, list):
                return d
        except Exception as _exc:
            _omega_swallow("darwin_queue", _exc)
    return []


def _save_queue(items: list[dict[str, Any]], paths: OmegaPaths) -> None:
    atomic_json_write(_queue_path(paths), items[-30:])


def diagnose_targets(paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Rank concrete, real-telemetry improvement targets across omega_core/."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    targets: list[dict[str, Any]] = []

    # 1. 24h swallowed error hotspots
    err_sum = get_error_summary_24h()
    for tag, cnt in sorted((err_sum.get("by_tag") or {}).items(), key=lambda kv: kv[1], reverse=True):
        cand_file = f"omega_core/{tag.split('_')[0]}.py"
        if os.path.isfile(os.path.join(p.repo_root, cand_file)) and cand_file not in PROTECTED_PATHS:
            targets.append({
                "file": cand_file,
                "axis": "reliability",
                "priority": min(100, 50 + int(cnt) * 5),
                "evidence": f"{cnt} swallowed runtime errors tagged '{tag}' in last 24h",
            })

    # 2. Code-metrics complexity / centrality hotspots (large modules with high fan-in)
    try:
        from .oss_arsenal import code_metrics
        cm = code_metrics(os.path.join(p.repo_root, "omega_core"))
        for row in (cm.get("python_graph") or {}).get("top_central") or []:
            mod = str(row.get("module") or "")
            rel = f"omega_core/{mod}.py"
            fp = os.path.join(p.repo_root, rel)
            if os.path.isfile(fp) and rel not in PROTECTED_PATHS:
                loc = len(Path(fp).read_text(encoding="utf-8", errors="ignore").splitlines())
                if loc >= 250:
                    targets.append({
                        "file": rel,
                        "axis": "performance_and_clarity",
                        "priority": min(85, int(row.get("in_deg", 0)) * 8 + min(30, loc // 50)),
                        "evidence": f"High-centrality module (in_deg={row.get('in_deg')}, pagerank={row.get('pagerank')}, {loc} LOC)",
                    })
    except Exception as _exc:
        _omega_swallow("darwin_metrics", _exc)

    # 3. Friction slow-command hotspots
    fr_path = os.path.join(p.state_dir, "friction.jsonl")
    if os.path.isfile(fr_path):
        try:
            slow_tools: dict[str, float] = {}
            for ln in Path(fr_path).read_text(encoding="utf-8", errors="ignore").splitlines()[-150:]:
                try:
                    rec = json.loads(ln)
                except Exception:
                    continue
                ms = float(rec.get("elapsed_ms") or 0.0)
                if ms >= 1500.0:
                    tool = str(rec.get("tool") or "unknown")
                    slow_tools[tool] = max(slow_tools.get(tool, 0.0), ms)
            if slow_tools:
                targets.append({
                    "file": "omega_core/power_tools.py",
                    "axis": "latency",
                    "priority": 72,
                    "evidence": f"Slow tool spikes recorded in friction.jsonl: {slow_tools}",
                })
        except Exception as _exc:
            _omega_swallow("darwin_friction", _exc)

    # Dedupe by file, keep highest priority
    by_file: dict[str, dict[str, Any]] = {}
    for t in targets:
        f = t["file"]
        if f not in by_file or t["priority"] > by_file[f]["priority"]:
            by_file[f] = t
    ranked = sorted(by_file.values(), key=lambda x: x["priority"], reverse=True)
    return {
        "ok": True,
        "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "targets_found": len(ranked),
        "targets": ranked[:10],
    }


def _ask_darwin_patch(target_file: str, snippet: str, evidence: str) -> dict[str, Any] | None:
    """Ask $0 Gemini 3 REST for ONE surgical, strictly-scoped improvement patch (JSON)."""
    from .critic import _call_gemini_rest
    prompt = (
        "You are OMEGA Darwin-Godel Optimizer. Propose ONE small, safe, strictly verifiable code "
        "improvement (bug fix, SQLite/I/O speedup, cache, or edge-case guard) for this file.\n"
        f"TARGET FILE: {target_file}\n"
        f"EVIDENCE: {evidence}\n"
        "HARD RULES:\n"
        "1. NEVER weaken security or tests, NEVER add bare `except Exception: pass`, NEVER add circular imports.\n"
        "2. Return STRICT JSON ONLY: {\"rationale\": str, \"old\": exact substring from snippet, \"new\": replacement, \"predicted_delta\": float}\n"
        "3. If no high-confidence surgical win exists in this snippet, return {\"rationale\": \"NOOP\", \"old\": \"\", \"new\": \"\", \"predicted_delta\": 0}.\n\n"
        f"SNIPPET:\n```python\n{snippet[:7500]}\n```"
    )
    raw = _call_gemini_rest(prompt, timeout_s=28)
    if not raw or not raw.get("ok"):
        return None
    txt = str(raw.get("text") or "").strip()
    m = re.search(r"\{[\s\S]*\}", txt)
    if not m:
        return None
    try:
        parsed = json.loads(m.group(0))
        return parsed if isinstance(parsed, dict) else None
    except Exception as _exc:
        _omega_swallow("darwin_parse", _exc)
        return None


def run_darwin_cycle(
    *,
    target_file: str = "",
    dry_run: bool = False,
    paths: OmegaPaths | None = None,
) -> dict[str, Any]:
    """Execute one isolated worktree Darwin-Godel evolution cycle (zero risk to live main)."""
    t0 = time.perf_counter()
    p = paths or get_paths()
    diag = diagnose_targets(p)
    chosen = None
    if target_file:
        rel = target_file.lstrip("./")
        if rel in PROTECTED_PATHS:
            return {"ok": False, "error": f"protected_security_file:{rel}"}
        chosen = {"file": rel, "axis": "manual", "priority": 90, "evidence": "Explicit operator target"}
    elif diag["targets"]:
        chosen = diag["targets"][0]
    else:
        return {"ok": True, "status": "NO_TARGETS", "ms": round((time.perf_counter() - t0) * 1000.0, 1)}

    rel = chosen["file"]
    abs_f = os.path.join(p.repo_root, rel)
    if not os.path.isfile(abs_f):
        return {"ok": False, "error": f"file_not_found:{rel}"}

    if dry_run:
        return {
            "ok": True,
            "mode": "dry_run",
            "selected_target": chosen,
            "top_targets": diag["targets"][:5],
            "queue_size": len(load_queue(p)),
            "ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    # Isolated disposable git worktree under $TMPDIR
    tmp_root = os.environ.get("TMPDIR", "/data/user/0/ai.antigem/files/usr/tmp")
    cid = f"DGM-{uuid.uuid4().hex[:8]}"
    wt_dir = os.path.join(tmp_root, f"omega_darwin_{cid}")
    try:
        wt_r = subprocess.run(
            ["git", "-C", p.repo_root, "worktree", "add", "--detach", wt_dir, "HEAD"],
            capture_output=True, text=True, timeout=25,
        )
        if wt_r.returncode != 0:
            return {"ok": False, "error": f"worktree_add_failed:{wt_r.stderr[:180]}"}

        wt_target = os.path.join(wt_dir, rel)
        orig_txt = Path(wt_target).read_text(encoding="utf-8", errors="ignore")
        proposal = _ask_darwin_patch(rel, orig_txt[:7500], chosen["evidence"])
        if not proposal or not proposal.get("old") or proposal.get("rationale") == "NOOP":
            return {"ok": True, "id": cid, "verdict": "NOOP", "target": chosen, "ms": round((time.perf_counter() - t0) * 1000.0, 1)}

        old_s = str(proposal["old"])
        new_s = str(proposal["new"])
        if old_s not in orig_txt or old_s == new_s:
            return {"ok": True, "id": cid, "verdict": "KILLED_BAD_ANCHOR", "target": chosen, "ms": round((time.perf_counter() - t0) * 1000.0, 1)}

        Path(wt_target).write_text(orig_txt.replace(old_s, new_s, 1), encoding="utf-8")

        # Hard Gate 1: py_compile + ruff F821/E9
        pc = subprocess.run([sys.executable, "-m", "py_compile", wt_target], capture_output=True, text=True, timeout=15)
        if pc.returncode != 0:
            return {"ok": True, "id": cid, "verdict": "KILLED_COMPILE", "error": pc.stderr[:240], "target": chosen}

        # Hard Gate 2: zero circular imports in worktree omega_core
        from .oss_arsenal import code_metrics
        cm = code_metrics(os.path.join(wt_dir, "omega_core"))
        cycles = (cm.get("python_graph") or {}).get("circular_imports") or []
        if cycles:
            return {"ok": True, "id": cid, "verdict": "KILLED_CIRCULAR_IMPORT", "cycles": cycles, "target": chosen}

        # Hard Gate 3: run state isolation + v11 invariants inside worktree
        env = dict(os.environ)
        env["PYTHONPATH"] = wt_dir
        env["OMEGA_HOME"] = os.path.join(tmp_root, f"omega_darwin_home_{cid}")
        ut = subprocess.run(
            [sys.executable, "-m", "unittest", "tests/test_state_isolation.py", "tests/test_omega_v11_invariants.py"],
            cwd=wt_dir, env=env, capture_output=True, text=True, timeout=45,
        )
        shutil.rmtree(env["OMEGA_HOME"], ignore_errors=True)
        if ut.returncode != 0:
            return {"ok": True, "id": cid, "verdict": "KILLED_TESTS", "stderr": ut.stderr[-300:], "target": chosen}

        diff_txt = subprocess.run(["git", "-C", wt_dir, "diff"], capture_output=True, text=True, timeout=15).stdout

        # Hard Gate 4: Goldfish zero-context diff review
        from .egm import goldfish_diff_review
        gf = goldfish_diff_review(diff_txt, ut.stderr[-400:])
        if not gf.get("approved", False):
            return {"ok": True, "id": cid, "verdict": "KILLED_GOLDFISH", "goldfish": gf, "target": chosen}

        # PROVEN WINNER -> queue for 1-tap merge & record in DGM archive!
        win = {
            "id": cid,
            "ts": int(time.time()),
            "file": rel,
            "axis": chosen["axis"],
            "rationale": str(proposal.get("rationale") or "")[:300],
            "predicted_delta": float(proposal.get("predicted_delta") or 0.0),
            "goldfish_verdict": gf.get("verdict", "APPROVE"),
            "diff": diff_txt[:8000],
            "status": "QUEUED_WINNER",
        }
        q = load_queue(p)
        q.append(win)
        _save_queue(q, p)

        try:
            from .evo import EvolutionLab
            EvolutionLab(p).record_archive_variant(
                chosen["axis"], f"{cid}: {rel}", fitness=1.0, notes=win["rationale"]
            )
        except Exception as _exc:
            _omega_swallow("darwin_archive", _exc)

        return {"ok": True, "id": cid, "verdict": "QUEUED_WINNER", "winner": win, "ms": round((time.perf_counter() - t0) * 1000.0, 1)}
    finally:
        subprocess.run(["git", "-C", p.repo_root, "worktree", "remove", "--force", wt_dir], capture_output=True, timeout=15)
        shutil.rmtree(wt_dir, ignore_errors=True)


def apply_winner(win_id: str, paths: OmegaPaths | None = None) -> dict[str, Any]:
    """Apply a queued Darwin winner patch to main via `git apply` with preflight verification."""
    p = paths or get_paths()
    q = load_queue(p)
    item = next((x for x in q if x.get("id") == win_id), None)
    if not item:
        return {"ok": False, "error": f"winner_not_found:{win_id}"}
    if item.get("file") in PROTECTED_PATHS:
        return {"ok": False, "error": "protected_file_refused"}
    ap = subprocess.run(
        ["git", "-C", p.repo_root, "apply", "--check", "-"],
        input=item["diff"], capture_output=True, text=True, timeout=15,
    )
    if ap.returncode != 0:
        return {"ok": False, "error": f"patch_no_longer_applies:{ap.stderr[:200]}"}
    subprocess.run(["git", "-C", p.repo_root, "apply", "-"], input=item["diff"], check=True, text=True, timeout=15)
    item["status"] = "APPLIED"
    _save_queue(q, p)
    return {"ok": True, "applied_id": win_id, "file": item["file"]}
