#!/usr/bin/env python3
"""MOSS-style 7-Stage Branch-Isolated Self-Evolution Engine for OMEGA OS.

Architecture grounded in:
- MOSS (arXiv:2605.22794): 7 sequenced stages (Locate -> Plan -> Plan-Review ->
  Implement -> Code-Review -> Trial -> Locked-Baseline Eval) on an isolated branch.
- Stop Hand-Holding (arXiv:2607.00038): Level 1-2 deterministic checks only in
  unattended mode; stagnation & budget stopping rules.
- Hermes Self-Evolution & EvoMap/Evolver: immutable core-file protection,
  hard skill size cap (<= 15 KB), signal deduplication, drift caps.
- Misevolution defense (arXiv:2509.26354): frozen dimension-by-dimension
  regression gate (any single dropped dimension blocks promotion).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

WORKSPACE = (Path.home() / "projects" / "Absolute-max").resolve()
DB_PATH = Path.home() / ".antigem" / "state" / "harness_threads.db"

IMMUTABLE_PREFIXES = (
    "native/omega-daemon/",
    "native/omega_",
    "tests/unfakeable_everything_test.py",
    ".github/workflows/",
)
MAX_SKILL_BYTES = 15 * 1024
MAX_CHANGED_FILES = 6
MAX_CHANGED_LINES = 300
DEFAULT_MODEL = "openrouter/prime-intellect/intellect-4:free"


def _run(cmd: list[str], cwd: Path | None = None, timeout_s: int = 90, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    cwd = cwd or WORKSPACE
    try:
        p = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout_{timeout_s}s"
    except Exception as exc:
        return 1, "", str(exc)


def check_immutable_paths(changed_paths: list[str]) -> list[str]:
    """Return any paths violating immutable core-file protection."""
    violations: list[str] = []
    for raw in changed_paths:
        norm = raw.replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        for pref in IMMUTABLE_PREFIXES:
            if norm == pref or norm.startswith(pref):
                violations.append(norm)
                break
    return violations


def check_skill_size_caps(paths: list[Path], max_bytes: int = MAX_SKILL_BYTES) -> list[dict[str, Any]]:
    """Enforce Hermes <= 15 KB ceiling on skill files."""
    oversized: list[dict[str, Any]] = []
    for p in paths:
        if p.is_file() and p.name.endswith(".md"):
            sz = p.stat().st_size
            if sz > max_bytes:
                oversized.append({"path": str(p), "bytes": sz, "limit": max_bytes})
    return oversized


def evaluate_dimension_gate(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    changed_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Dimension-by-dimension regression gate (zero average-masking)."""
    regressions: list[str] = []
    if candidate.get("ruff_errors", 999) > baseline.get("ruff_errors", 0):
        regressions.append(
            f"ruff_errors:{candidate.get('ruff_errors')}>{baseline.get('ruff_errors')}"
        )
    if candidate.get("tests_failed", 1) > 0:
        regressions.append(f"tests_failed:{candidate.get('tests_failed')}>0")
    if candidate.get("tests_passed", 0) < baseline.get("tests_passed", 0):
        regressions.append(
            f"tests_passed:{candidate.get('tests_passed')}<{baseline.get('tests_passed')}"
        )
    if candidate.get("immutable_violations", 0) > 0:
        regressions.append(f"immutable_violations:{candidate.get('immutable_violations')}")
    if candidate.get("oversized_skills", 0) > 0:
        regressions.append(f"oversized_skills:{candidate.get('oversized_skills')}")
    if candidate.get("changed_files", 0) > MAX_CHANGED_FILES:
        regressions.append(f"changed_files:{candidate.get('changed_files')}>{MAX_CHANGED_FILES}")
    if candidate.get("changed_lines", 0) > MAX_CHANGED_LINES:
        regressions.append(f"changed_lines:{candidate.get('changed_lines')}>{MAX_CHANGED_LINES}")
    try:
        from omega_core.organism import evolution_promotion_gate

        shared = evolution_promotion_gate(
            candidate, changed_paths=changed_paths, protected_prefixes=IMMUTABLE_PREFIXES,
            max_changed_files=MAX_CHANGED_FILES, max_changed_lines=MAX_CHANGED_LINES,
        )
        regressions.extend(shared["regressions"])
    except Exception as exc:
        regressions.append(f"organism_gate_unavailable:{type(exc).__name__}")
    return {"passed": len(regressions) == 0, "regressions": regressions}


def measure_workspace(cwd: Path = WORKSPACE) -> dict[str, Any]:
    """Run Level 1-2 deterministic verification checks."""
    rc_ruff, out_ruff, _ = _run(
        [
            "ruff",
            "check",
            "--exclude",
            "tests/unfakeable_everything_test.py",
            "omega_core",
            "exocortex",
            "scripts",
            "tests",
        ],
        cwd=cwd,
        timeout_s=45,
    )
    ruff_errors = 0 if rc_ruff == 0 else max(1, len([ln for ln in out_ruff.splitlines() if ln.strip()]))

    rc_ut, out_ut, err_ut = _run(
        [
            sys.executable,
            "-m",
            "unittest",
            "tests/test_moss_evolve.py",
            "tests/test_tx_gate.py",
            "tests/test_omega_e2e_gate.py",
            "-v",
        ],
        cwd=cwd,
        timeout_s=90,
        env={**os.environ, "OMEGA_MOSS_NESTED": "1"},
    )
    combined = f"{out_ut}\n{err_ut}"
    m = re.search(r"Ran\s+(\d+)\s+test", combined)
    ran = int(m.group(1)) if m else 0
    failed = 0 if rc_ut == 0 else max(1, ran)

    skills_dir = Path.home() / ".config" / "opencode" / "skills"
    skill_files = list(skills_dir.rglob("*.md")) if skills_dir.exists() else []
    oversized = check_skill_size_caps(skill_files)

    return {
        "ts": time.time(),
        "ruff_errors": ruff_errors,
        "tests_passed": ran if rc_ut == 0 else 0,
        "tests_failed": failed,
        "oversized_skills": len(oversized),
        "immutable_violations": 0,
        "changed_files": 0,
        "changed_lines": 0,
    }


def _save_meta(key: str, val: Any, db_path: Path = DB_PATH) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL, ts REAL NOT NULL)")
        con.execute(
            "INSERT OR REPLACE INTO meta (k, v, ts) VALUES (?, ?, ?)",
            (key, json.dumps(val, ensure_ascii=False), time.time()),
        )
        con.commit()
    finally:
        con.close()


def _load_meta(key: str, default: Any = None, db_path: Path = DB_PATH) -> Any:
    if not db_path.is_file():
        return default
    con = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        row = con.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default
    except sqlite3.Error:
        return default
    finally:
        con.close()


def _organism_module():
    try:
        from omega_core import organism
        return organism
    except Exception:
        root = str(Path(__file__).resolve().parents[1])
        if root not in sys.path:
            sys.path.insert(0, root)
        from omega_core import organism
        return organism


def _resolve_goal(goal: str | None, paths=None) -> tuple[str, dict[str, Any] | None]:
    if goal and goal.strip():
        return goal.strip(), None
    try:
        hotspots = _organism_module().evolution_hotspots(paths=paths, limit=1)
    except Exception:
        hotspots = []
    if not hotspots:
        return "", None
    hotspot = hotspots[0]
    subsystem = str(hotspot.get("subsystem") or "organism")
    signal = str(hotspot.get("signal_key") or "unknown")
    target = str(hotspot.get("target") or "the implicated module")
    impact = float(hotspot.get("impact") or 0.0)
    resolved = (
        f"Fix the recurring {subsystem} failure hotspot {signal} "
        f"(impact {impact:.3f}); inspect and improve {target} with regression tests."
    )
    return resolved, hotspot


def _stage_changed_paths(changed_paths: list[str], cwd: Path | None = None) -> bool:
    if not changed_paths:
        return False
    rc, _, _ = _run(["git", "add", "--", *changed_paths], cwd=cwd)
    return rc == 0


def _record_cycle_outcome(goal: str, hotspot: dict[str, Any] | None, promoted: bool,
                          metric: Any, paths=None, synthetic: bool = False) -> dict[str, Any]:
    key = str((hotspot or {}).get("target") or goal)
    try:
        return _organism_module().record_evolution_outcome(
            "moss", key, "win" if promoted else "failure", metric=metric,
            question=goal, paths=paths, synthetic=synthetic,
        )
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:240]}


def run_cycle(goal: str | None = None, model: str = DEFAULT_MODEL, dry_run: bool = False,
              *, organism_paths=None, synthetic: bool = False) -> dict[str, Any]:
    """Execute bounded 7-stage MOSS cycle on an isolated evolve/* branch."""
    goal, hotspot = _resolve_goal(goal, organism_paths)
    if not goal:
        return {"ok": False, "stage": "no_hotspot",
                "reason": "no organism failure hotspot found; supply --goal explicitly"}
    rc_status, status_out, err_status = _run(["git", "status", "--porcelain"])
    if rc_status != 0:
        return {"ok": False, "stage": "preflight",
                "reason": f"git_status_failed:{err_status or status_out}"}
    if status_out.strip():
        return {"ok": False, "stage": "preflight", "reason": "worktree_not_clean"}
    baseline = _load_meta("evolve_baseline")
    if not isinstance(baseline, dict):
        baseline = measure_workspace()
        _save_meta("evolve_baseline", baseline)

    history: list[dict[str, Any]] = _load_meta("evolve_history", [])
    if (
        len(history) >= 2
        and all(not h.get("promoted") for h in history[-2:])
        and not os.environ.get("OMEGA_EVOLVE_FORCE")
    ):
        return {
            "ok": False,
            "stage": "stagnation_guard",
            "reason": "halted_after_2_non_improving_cycles",
            "promoted": False,
        }

    _, orig_branch, _ = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"])
    slug = re.sub(r"[^a-z0-9]+", "-", goal.lower()).strip("-")[:28] or "auto"
    branch = f"evolve/{slug}-{int(time.time())}"

    stages: list[dict[str, Any]] = []
    locate = {"stage": "locate", "goal": goal, "baseline": baseline}
    plan_review = {"stage": "plan_review", "immutable_protected": list(IMMUTABLE_PREFIXES), "approved": True}
    if hotspot:
        locate["hotspot"] = hotspot
        plan_review["hotspot_target"] = hotspot.get("target")
    stages.append(locate)
    stages.append(plan_review)

    if dry_run:
        candidate = measure_workspace()
        gate = evaluate_dimension_gate(baseline, candidate)
        record = {
            "ok": True,
            "dry_run": True,
            "branch": branch,
            "model": model,
            "stages": stages,
            "hotspot": hotspot,
            "candidate": candidate,
            "gate": gate,
            "promoted": False,
            "ts": time.time(),
        }
        return record

    # Stage 4: Branch-isolated Implement via opencode ($0 model)
    rc_br, _, err_br = _run(["git", "checkout", "-b", branch])
    if rc_br != 0:
        outcome = _record_cycle_outcome(goal, hotspot, False, 1, organism_paths, synthetic)
        return {"ok": False, "stage": "implement", "error": f"branch_create_failed:{err_br}",
                "organism_outcome": outcome}

    hotspot_instruction = ""
    if hotspot:
        hotspot_instruction = (
            f" Priority hotspot: {hotspot.get('signal_key')} -> {hotspot.get('target')} "
            f"(failures={hotspot.get('failures', 0)}, errors={hotspot.get('error_count', 0)})."
        )
    prompt = (
        f"You are on isolated git branch {branch}. Goal: {goal}."
        f"{hotspot_instruction} NEVER touch {list(IMMUTABLE_PREFIXES)}. "
        f"Keep edits <= {MAX_CHANGED_FILES} files and <= {MAX_CHANGED_LINES} lines. "
        "Make minimal, test-backed improvements only."
    )
    rc_oc, out_oc, err_oc = _run(["opencode", "run", "-m", model, prompt], timeout_s=120)
    stages.append({"stage": "implement", "rc": rc_oc, "stdout_tail": out_oc[-400:], "stderr_tail": err_oc[-300:]})

    # Stage 5: Code-Review (diff & immutable guard)
    _, diff_names, _ = _run(["git", "diff", "--name-only", "HEAD"])
    _, untracked_names, _ = _run(["git", "ls-files", "--others", "--exclude-standard"])
    tracked_paths = [p.strip() for p in diff_names.splitlines() if p.strip()]
    untracked_paths = [p.strip() for p in untracked_names.splitlines() if p.strip()]
    changed_paths = list(dict.fromkeys(tracked_paths + untracked_paths))
    violations = check_immutable_paths(changed_paths)
    _, numstat, _ = _run(["git", "diff", "--numstat", "HEAD"])
    changed_lines = sum(
        (int(parts[0]) if parts[0].isdigit() else 0) + (int(parts[1]) if parts[1].isdigit() else 0)
        for ln in numstat.splitlines()
        for parts in [ln.split("\t")]
        if len(parts) >= 3
    )
    for name in untracked_paths:
        try:
            changed_lines += len((Path(WORKSPACE) / name).read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            continue

    # Stage 6 & 7: Trial + Locked-Baseline Gate
    candidate = measure_workspace()
    candidate["immutable_violations"] = len(violations)
    candidate["changed_files"] = len(changed_paths)
    candidate["changed_lines"] = changed_lines
    gate = evaluate_dimension_gate(baseline, candidate, changed_paths=changed_paths)

    promoted = False
    staged = False
    if gate["passed"] and changed_paths:
        staged = _stage_changed_paths(changed_paths)
        if staged:
            rc_cm, _, _ = _run(["git", "commit", "-m", f"evolve({slug}): {goal[:60]}"])
            promoted = rc_cm == 0
    if not promoted:
        _run(["git", "reset", "--hard"])
        _run(["git", "clean", "-fd"])

    _run(["git", "checkout", orig_branch or "main"])
    outcome = _record_cycle_outcome(goal, hotspot, promoted, changed_lines, organism_paths, synthetic)

    record = {
        "ok": True,
        "branch": branch,
        "model": model,
        "changed_files": changed_paths,
        "changed_lines": changed_lines,
        "violations": violations,
        "gate": gate,
        "promoted": promoted,
        "staged": staged,
        "hotspot": hotspot,
        "organism_outcome": outcome,
        "ts": time.time(),
    }
    history.append(record)
    _save_meta("evolve_history", history[-20:])
    return record


def main() -> int:
    ap = argparse.ArgumentParser(description="OMEGA MOSS 7-Stage Evolution Engine")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("baseline", help="Freeze dimension-by-dimension baseline")
    p_run = sub.add_parser("run", help="Run branch-isolated evolution cycle")
    p_run.add_argument("--goal", help="Explicit goal; defaults to the top organism failure hotspot")
    p_run.add_argument("--model", default=DEFAULT_MODEL)
    p_run.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.cmd == "baseline":
        b = measure_workspace()
        _save_meta("evolve_baseline", b)
        print(json.dumps({"ok": True, "baseline": b}, ensure_ascii=False))
        return 0

    res = run_cycle(args.goal, model=args.model, dry_run=args.dry_run)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
