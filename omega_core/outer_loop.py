"""OMEGA Outer Loop: Meta-Harness + Self-Harness Automated Harness Optimizer ($0).

Implements the three-stage self-improving outer loop grounded in Meta-Harness
(arXiv:2603.28052) and Self-Harness (arXiv:2606.09498):
  1. Weakness Mining: evaluate the live harness and persist raw uncompressed
     traces under ~/.antigem/omega/outer_loop/candidates/run_NNN/traces/.
  2. Bounded Proposal: inspect raw filesystem history (prior diffs, scores,
     traces) and apply a bounded patch inside an isolated git worktree
     ($TMPDIR/omega_outer_loop_wt_*) with hard protected-file & diff-line guards.
  3. Regression-Gated Validation: run held-in + held-out checks in the worktree,
     archive elites in MAPElitesArchive, and promote ONLY on zero held-out
     regressions + strict score improvement (obeying omega policy).
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from omega_core import fast_json
from omega_core.qd_evolve import MAPElitesArchive

REPO_ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
STATE_DIR = HOME / ".antigem" / "omega" / "outer_loop"
CANDIDATES_DIR = STATE_DIR / "candidates"
ARCHIVE_PATH = STATE_DIR / "archive.json"
ERRORS_JSONL = HOME / ".antigem" / "state" / "errors.jsonl"

PROTECTED_PATTERNS = (
    "hooks/",
    "omega-pre-tool",
    "omega-post-tool",
    "constitution.py",
    "tx_gate.py",
    "mutation_gate.py",
    "superagent_policy.py",
    "OMEGA_MASTER_OPERATOR.md",
    ".gemini/",
    ".git/",
)

HELD_OUT_TEST_FILES = (
    "tests/test_superagent_upgrades.py",
    "tests/test_verification_and_decision_engines.py",
)

DEFAULT_MAX_DIFF_LINES = 80


def _tmp_root() -> Path:
    base = os.environ.get("TMPDIR") or str(HOME / ".antigem" / "tmp")
    p = Path(base)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _next_run_id(candidates_dir: Path = CANDIDATES_DIR) -> str:
    candidates_dir.mkdir(parents=True, exist_ok=True)
    nums: list[int] = []
    for child in candidates_dir.iterdir():
        m = re.fullmatch(r"run_(\d+)", child.name)
        if m:
            nums.append(int(m.group(1)))
    nxt = (max(nums) + 1) if nums else 0
    return f"run_{nxt:03d}"


def check_patch_safety(
    diff_text: str,
    *,
    max_diff_lines: int = DEFAULT_MAX_DIFF_LINES,
) -> dict[str, Any]:
    """Enforce protected-files shield and bounded line-diff budget on a unified diff."""
    touched_files: list[str] = []
    added = 0
    removed = 0
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            rel = line[6:].strip()
            if rel and rel != "/dev/null":
                touched_files.append(rel)
        elif line.startswith("--- a/"):
            rel = line[6:].strip()
            if rel and rel != "/dev/null" and rel not in touched_files:
                touched_files.append(rel)
        elif line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1

    changed_lines = added + removed
    violations: list[str] = []
    for rel in touched_files:
        norm = rel.replace("\\", "/")
        if norm.startswith("/") or ".." in norm.split("/"):
            violations.append(f"path_escape:{rel}")
        for pat in PROTECTED_PATTERNS:
            if pat in norm:
                violations.append(f"protected_file:{rel}")
                break

    if changed_lines > max_diff_lines:
        violations.append(f"diff_budget_exceeded:{changed_lines}>{max_diff_lines}")

    return {
        "safe": len(violations) == 0,
        "touched_files": sorted(set(touched_files)),
        "added_lines": added,
        "removed_lines": removed,
        "changed_lines": changed_lines,
        "max_diff_lines": max_diff_lines,
        "violations": violations,
    }


def _run_cmd(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    timeout: int = 90,
) -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return {
            "rc": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
            "timed_out": False,
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "rc": 124,
            "stdout": (exc.stdout or "") if isinstance(exc.stdout, str) else "",
            "stderr": f"TIMEOUT after {timeout}s",
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
            "timed_out": True,
        }
    except FileNotFoundError as exc:
        return {
            "rc": 127,
            "stdout": "",
            "stderr": str(exc),
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
            "timed_out": False,
        }


def _measure_import_ms(worktree: Path, runs: int = 3) -> float:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(worktree)
    samples: list[float] = []
    for _ in range(runs):
        t0 = time.monotonic()
        res = _run_cmd(
            [sys.executable, "-c", "import omega_core.cli"],
            cwd=worktree,
            env=env,
            timeout=20,
        )
        if res["rc"] == 0:
            samples.append((time.monotonic() - t0) * 1000.0)
    return round(statistics.median(samples), 1) if samples else 9999.0


def evaluate_worktree(
    worktree: Path,
    traces_dir: Path,
    *,
    changed_files: list[str] | None = None,
    full_e2e: bool = False,
) -> dict[str, Any]:
    """Run unfakeable held-in + held-out verification inside worktree and save raw traces."""
    traces_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(worktree)

    # 1. Syntax / compile check on changed Python files (or core package)
    py_targets: list[str] = []
    for rel in (changed_files or []):
        if rel.endswith(".py") and (worktree / rel).exists():
            py_targets.append(rel)
    if not py_targets:
        py_targets = ["omega_core/cli.py", "omega_core/outer_loop.py"]
        py_targets = [p for p in py_targets if (worktree / p).exists()]

    compile_res = _run_cmd(
        [sys.executable, "-m", "py_compile", *py_targets],
        cwd=worktree,
        env=env,
        timeout=30,
    )
    (traces_dir / "py_compile.log").write_text(
        compile_res["stdout"] + "\n" + compile_res["stderr"], encoding="utf-8"
    )
    py_compile_ok = compile_res["rc"] == 0

    # 2. Ruff lint check (held-in quality signal)
    ruff_bin = shutil.which("ruff")
    ruff_errors = 0
    ruff_available = bool(ruff_bin)
    if ruff_bin:
        ruff_res = _run_cmd(
            [ruff_bin, "check", "--output-format", "concise", "omega_core", "exocortex", "adapters", "tests"],
            cwd=worktree,
            env=env,
            timeout=60,
        )
        raw_ruff = ruff_res["stdout"] + "\n" + ruff_res["stderr"]
        (traces_dir / "ruff.log").write_text(raw_ruff, encoding="utf-8")
        if ruff_res["rc"] != 0:
            m = re.search(r"Found (\d+) error", raw_ruff)
            ruff_errors = int(m.group(1)) if m else max(1, len(ruff_res["stdout"].splitlines()))
    else:
        (traces_dir / "ruff.log").write_text("ruff not installed\n", encoding="utf-8")

    # 3. Held-out unit tests (must never regress)
    existing_tests = [t for t in HELD_OUT_TEST_FILES if (worktree / t).exists()]
    if existing_tests:
        test_res = _run_cmd(
            [sys.executable, "-m", "unittest", *existing_tests],
            cwd=worktree,
            env=env,
            timeout=90,
        )
    else:
        test_res = {"rc": 0, "stdout": "no held-out tests found", "stderr": "", "elapsed_ms": 0.0}
    (traces_dir / "held_out_tests.log").write_text(
        test_res["stdout"] + "\n" + test_res["stderr"], encoding="utf-8"
    )
    held_out_tests_ok = test_res["rc"] == 0

    # 4. Optional full omega e2e gate
    e2e_ok = True
    e2e_ms = 0.0
    if full_e2e:
        e2e_res = _run_cmd(
            [sys.executable, "-m", "omega_core.cli", "e2e"],
            cwd=worktree,
            env=env,
            timeout=180,
        )
        (traces_dir / "e2e.log").write_text(
            e2e_res["stdout"] + "\n" + e2e_res["stderr"], encoding="utf-8"
        )
        e2e_ok = e2e_res["rc"] == 0
        e2e_ms = float(e2e_res["elapsed_ms"])

    # 5. Live error log snapshot (held-in weakness mining signal)
    errors_count = 0
    if ERRORS_JSONL.exists():
        raw_err = ERRORS_JSONL.read_text(encoding="utf-8", errors="replace").splitlines()
        errors_count = len([ln for ln in raw_err if ln.strip()])
        (traces_dir / "errors_tail.jsonl").write_text("\n".join(raw_err[-20:]), encoding="utf-8")

    # 6. Import latency benchmark
    import_ms = _measure_import_ms(worktree, runs=3)

    held_out_ok = py_compile_ok and held_out_tests_ok and e2e_ok
    speed_bonus = max(0.0, min(20.0, 20.0 - (import_ms / 50.0)))
    ruff_score = max(0.0, 40.0 - (ruff_errors * 4.0))
    test_score = 40.0 if held_out_ok else 0.0
    fitness = round(test_score + ruff_score + speed_bonus, 3)

    weaknesses: list[str] = []
    if not py_compile_ok:
        weaknesses.append("py_compile_failed")
    if not held_out_tests_ok:
        weaknesses.append("held_out_tests_failed")
    if full_e2e and not e2e_ok:
        weaknesses.append("omega_e2e_failed")
    if ruff_errors > 0:
        weaknesses.append(f"ruff_errors:{ruff_errors}")
    if errors_count > 0:
        weaknesses.append(f"runtime_errors_jsonl:{errors_count}")
    if import_ms > 250.0:
        weaknesses.append(f"slow_cli_import_ms:{import_ms}")

    return {
        "held_out_ok": held_out_ok,
        "py_compile_ok": py_compile_ok,
        "held_out_tests_ok": held_out_tests_ok,
        "e2e_ok": e2e_ok,
        "e2e_ms": e2e_ms,
        "ruff_available": ruff_available,
        "ruff_errors": ruff_errors,
        "runtime_errors_count": errors_count,
        "import_ms": import_ms,
        "fitness": fitness,
        "weaknesses": weaknesses,
        "ts": round(time.time(), 2),
    }


def _load_latest_baseline(candidates_dir: Path = CANDIDATES_DIR) -> dict[str, Any] | None:
    if not candidates_dir.exists():
        return None
    runs = sorted(
        [d for d in candidates_dir.iterdir() if d.is_dir() and re.fullmatch(r"run_\d+", d.name)],
        key=lambda p: p.name,
        reverse=True,
    )
    for r in runs:
        sc = r / "score.json"
        mf = r / "manifest.json"
        if sc.exists() and mf.exists():
            mdata = fast_json.loads(mf.read_text(encoding="utf-8"))
            if mdata.get("kind") in ("baseline", "accepted_candidate") or mdata.get("decision") == "ACCEPTED":
                sdata = fast_json.loads(sc.read_text(encoding="utf-8"))
                return {"run_id": r.name, "manifest": mdata, "score": sdata}
    return None


def mine_baseline(
    *,
    repo_root: Path = REPO_ROOT,
    candidates_dir: Path = CANDIDATES_DIR,
    archive_path: Path = ARCHIVE_PATH,
    full_e2e: bool = False,
) -> dict[str, Any]:
    """Stage 1: Evaluate live repo, persist raw traces, and record baseline run."""
    run_id = _next_run_id(candidates_dir)
    run_dir = candidates_dir / run_id
    traces_dir = run_dir / "traces"
    score = evaluate_worktree(repo_root, traces_dir, full_e2e=full_e2e)
    head = _run_cmd(["git", "rev-parse", "--short", "HEAD"], cwd=repo_root, timeout=10)["stdout"].strip()
    manifest = {
        "run_id": run_id,
        "kind": "baseline",
        "decision": "BASELINE",
        "base_commit": head,
        "target_files": [],
        "hypothesis": "baseline_weakness_mining",
        "ts": round(time.time(), 2),
    }
    (run_dir / "manifest.json").write_text(fast_json.dumps(manifest, indent=2), encoding="utf-8")
    (run_dir / "score.json").write_text(fast_json.dumps(score, indent=2), encoding="utf-8")
    (run_dir / "diff.patch").write_text("", encoding="utf-8")

    arch = MAPElitesArchive(archive_path, axis_x_name="simplicity", axis_y_name="cleanliness")
    cleanliness = max(0.0, min(1.0, 1.0 - (score["ruff_errors"] / 20.0)))
    arch.submit(
        run_id,
        {"run_id": run_id, "kind": "baseline", "base_commit": head},
        fitness=score["fitness"],
        behavior_x=1.0,
        behavior_y=cleanliness,
        metadata={"weaknesses": score["weaknesses"]},
    )
    return {"run_id": run_id, "run_dir": str(run_dir), "manifest": manifest, "score": score}


def _create_worktree(repo_root: Path, run_id: str) -> Path:
    wt = _tmp_root() / f"omega_outer_loop_wt_{run_id}_{os.getpid()}"
    if wt.exists():
        shutil.rmtree(wt, ignore_errors=True)
    res = _run_cmd(["git", "worktree", "add", "--detach", str(wt), "HEAD"], cwd=repo_root, timeout=30)
    if res["rc"] != 0:
        raise RuntimeError(f"git worktree add failed: {res['stderr'].strip()}")
    return wt


def _remove_worktree(repo_root: Path, wt: Path) -> None:
    _run_cmd(["git", "worktree", "remove", "--force", str(wt)], cwd=repo_root, timeout=30)
    if wt.exists():
        shutil.rmtree(wt, ignore_errors=True)


def evaluate_patch_candidate(
    diff_text: str,
    *,
    hypothesis: str = "manual_patch_candidate",
    repo_root: Path = REPO_ROOT,
    candidates_dir: Path = CANDIDATES_DIR,
    archive_path: Path = ARCHIVE_PATH,
    max_diff_lines: int = DEFAULT_MAX_DIFF_LINES,
    full_e2e: bool = False,
    allow_equal_fitness: bool = False,
) -> dict[str, Any]:
    """Stage 3: Validate a unified diff inside an isolated git worktree against baseline."""
    baseline = _load_latest_baseline(candidates_dir)
    if baseline is None:
        base_out = mine_baseline(
            repo_root=repo_root,
            candidates_dir=candidates_dir,
            archive_path=archive_path,
            full_e2e=full_e2e,
        )
        baseline = {"run_id": base_out["run_id"], "manifest": base_out["manifest"], "score": base_out["score"]}

    run_id = _next_run_id(candidates_dir)
    run_dir = candidates_dir / run_id
    traces_dir = run_dir / "traces"
    traces_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "diff.patch").write_text(diff_text, encoding="utf-8")

    safety = check_patch_safety(diff_text, max_diff_lines=max_diff_lines)
    if not safety["safe"] or not diff_text.strip():
        reason = "empty_patch" if not diff_text.strip() else ",".join(safety["violations"])
        manifest = {
            "run_id": run_id,
            "kind": "candidate",
            "parent_run_id": baseline["run_id"],
            "decision": "REJECTED",
            "reason": reason,
            "hypothesis": hypothesis,
            "safety": safety,
            "ts": round(time.time(), 2),
        }
        score = {"held_out_ok": False, "fitness": 0.0, "weaknesses": [reason]}
        (run_dir / "manifest.json").write_text(fast_json.dumps(manifest, indent=2), encoding="utf-8")
        (run_dir / "score.json").write_text(fast_json.dumps(score, indent=2), encoding="utf-8")
        return {"run_id": run_id, "decision": "REJECTED", "reason": reason, "safety": safety, "score": score}

    wt: Path | None = None
    try:
        wt = _create_worktree(repo_root, run_id)
        patch_file = run_dir / "diff.patch"
        apply_res = _run_cmd(["git", "apply", "--whitespace=nowarn", str(patch_file)], cwd=wt, timeout=20)
        (traces_dir / "git_apply.log").write_text(
            apply_res["stdout"] + "\n" + apply_res["stderr"], encoding="utf-8"
        )
        if apply_res["rc"] != 0:
            reason = "git_apply_failed"
            manifest = {
                "run_id": run_id,
                "kind": "candidate",
                "parent_run_id": baseline["run_id"],
                "decision": "REJECTED",
                "reason": reason,
                "hypothesis": hypothesis,
                "safety": safety,
                "ts": round(time.time(), 2),
            }
            score = {"held_out_ok": False, "fitness": 0.0, "weaknesses": [reason]}
            (run_dir / "manifest.json").write_text(fast_json.dumps(manifest, indent=2), encoding="utf-8")
            (run_dir / "score.json").write_text(fast_json.dumps(score, indent=2), encoding="utf-8")
            return {"run_id": run_id, "decision": "REJECTED", "reason": reason, "safety": safety, "score": score}

        score = evaluate_worktree(
            wt,
            traces_dir,
            changed_files=safety["touched_files"],
            full_e2e=full_e2e,
        )
    finally:
        if wt is not None:
            _remove_worktree(repo_root, wt)

    base_score = baseline["score"]
    base_fit = float(base_score.get("fitness", 0.0))
    cand_fit = float(score["fitness"])
    no_ruff_regression = int(score["ruff_errors"]) <= int(base_score.get("ruff_errors", 0))
    improved = (cand_fit >= base_fit) if allow_equal_fitness else (cand_fit > base_fit)

    if not score["held_out_ok"]:
        decision = "REJECTED"
        reason = "held_out_regression"
    elif not no_ruff_regression:
        decision = "REJECTED"
        reason = f"ruff_regression:{score['ruff_errors']}>{base_score.get('ruff_errors', 0)}"
    elif not improved:
        decision = "REJECTED"
        reason = f"no_fitness_gain:{cand_fit}<={base_fit}"
    else:
        decision = "ACCEPTED"
        reason = f"improved:{base_fit}->{cand_fit}"

    manifest = {
        "run_id": run_id,
        "kind": "accepted_candidate" if decision == "ACCEPTED" else "candidate",
        "parent_run_id": baseline["run_id"],
        "decision": decision,
        "reason": reason,
        "hypothesis": hypothesis,
        "safety": safety,
        "ts": round(time.time(), 2),
    }
    (run_dir / "manifest.json").write_text(fast_json.dumps(manifest, indent=2), encoding="utf-8")
    (run_dir / "score.json").write_text(fast_json.dumps(score, indent=2), encoding="utf-8")

    if decision == "ACCEPTED":
        (candidates_dir / "best.patch").write_text(diff_text, encoding="utf-8")
        arch = MAPElitesArchive(archive_path, axis_x_name="simplicity", axis_y_name="cleanliness")
        simplicity = max(0.0, min(1.0, 1.0 - (safety["changed_lines"] / max(1, max_diff_lines))))
        cleanliness = max(0.0, min(1.0, 1.0 - (score["ruff_errors"] / 20.0)))
        arch.submit(
            run_id,
            {"run_id": run_id, "hypothesis": hypothesis, "files": safety["touched_files"]},
            fitness=cand_fit,
            behavior_x=simplicity,
            behavior_y=cleanliness,
            metadata={"delta_fitness": round(cand_fit - base_fit, 3)},
        )

    return {
        "run_id": run_id,
        "decision": decision,
        "reason": reason,
        "baseline_fitness": base_fit,
        "candidate_fitness": cand_fit,
        "safety": safety,
        "score": score,
        "run_dir": str(run_dir),
    }


def _build_history_digest(candidates_dir: Path, max_runs: int = 5) -> str:
    if not candidates_dir.exists():
        return "No prior candidate history."
    runs = sorted(
        [d for d in candidates_dir.iterdir() if d.is_dir() and re.fullmatch(r"run_\d+", d.name)],
        key=lambda p: p.name,
        reverse=True,
    )[:max_runs]
    chunks: list[str] = []
    for r in runs:
        mf = fast_json.loads((r / "manifest.json").read_text(encoding="utf-8")) if (r / "manifest.json").exists() else {}
        sc = fast_json.loads((r / "score.json").read_text(encoding="utf-8")) if (r / "score.json").exists() else {}
        ruff_tail = ""
        if (r / "traces" / "ruff.log").exists():
            ruff_tail = (r / "traces" / "ruff.log").read_text(encoding="utf-8", errors="replace")[:400]
        chunks.append(
            f"- {r.name}: decision={mf.get('decision')} reason={mf.get('reason')} "
            f"fitness={sc.get('fitness')} import_ms={sc.get('import_ms')} "
            f"weaknesses={sc.get('weaknesses')} ruff_sample={ruff_tail!r}"
        )
    return "\n".join(chunks) if chunks else "No prior candidate history."


def run_llm_outer_loop(
    target_rel: str,
    *,
    iters: int = 1,
    repo_root: Path = REPO_ROOT,
    candidates_dir: Path = CANDIDATES_DIR,
    archive_path: Path = ARCHIVE_PATH,
    max_diff_lines: int = DEFAULT_MAX_DIFF_LINES,
    full_e2e: bool = False,
) -> dict[str, Any]:
    """Full Meta-Harness / Self-Harness loop using $0 llm_pool proposer + worktree validation."""
    from omega_core.llm_pool import call_free_llm

    norm_target = target_rel.replace("\\", "/").lstrip("/")
    for pat in PROTECTED_PATTERNS:
        if pat in norm_target:
            return {"ok": False, "error": f"target_protected:{norm_target}"}
    target_path = repo_root / norm_target
    if not target_path.exists():
        return {"ok": False, "error": f"target_not_found:{norm_target}"}

    if _load_latest_baseline(candidates_dir) is None:
        mine_baseline(
            repo_root=repo_root,
            candidates_dir=candidates_dir,
            archive_path=archive_path,
            full_e2e=full_e2e,
        )

    results: list[dict[str, Any]] = []
    src_text = target_path.read_text(encoding="utf-8")
    for idx in range(max(1, int(iters))):
        history = _build_history_digest(candidates_dir, max_runs=5)
        try:
            from omega_core.skill_distill import get_prompt_rules
            distilled_rules = "\n".join(get_prompt_rules(limit=6)) or "None yet."
        except Exception:
            distilled_rules = "None yet."
        prompt = (
            "You are a Meta-Harness outer-loop code optimizer. Inspect the raw candidate history "
            "and target Python file below, then propose ONE minimal, high-leverage edit that improves "
            "reliability, import speed, or code cleanliness without changing public behavior.\n"
            f"Target file: {norm_target}\n"
            f"Recent candidate history:\n{history}\nDistilled rules from prior sessions:\n{distilled_rules}\n\n"
            "Return STRICT JSON with keys: hypothesis (short string), old_str (exact verbatim snippet "
            "from the file, <= 25 lines), new_str (replacement snippet, <= 25 lines).\n\n"
            f"File content (first 6000 chars):\n{src_text[:6000]}"
        )
        llm_res = call_free_llm(prompt, max_tokens=1400, timeout_s=30.0, json_mode=True)
        if not llm_res.get("ok"):
            results.append({"iter": idx + 1, "ok": False, "error": "llm_pool_unavailable"})
            continue
        try:
            raw = llm_res["text"].strip()
            m = re.search(r"\{.*\}", raw, re.DOTALL)
            prop = fast_json.loads(m.group(0) if m else raw)
            old_str = str(prop["old_str"])
            new_str = str(prop["new_str"])
            hyp = str(prop.get("hypothesis", "llm_outer_loop_proposal"))[:200]
        except Exception as exc:
            results.append({"iter": idx + 1, "ok": False, "error": f"proposal_parse_failed:{exc}"})
            continue

        if not old_str or old_str == new_str or src_text.count(old_str) != 1:
            results.append({"iter": idx + 1, "ok": False, "error": "old_str_not_unique_or_noop"})
            continue

        # Generate exact unified diff inside a scratch worktree
        wt = _create_worktree(repo_root, f"prop_{idx}")
        try:
            wt_file = wt / norm_target
            wt_file.write_text(src_text.replace(old_str, new_str, 1), encoding="utf-8")
            diff_text = _run_cmd(["git", "diff", norm_target], cwd=wt, timeout=15)["stdout"]
        finally:
            _remove_worktree(repo_root, wt)

        ev = evaluate_patch_candidate(
            diff_text,
            hypothesis=hyp,
            repo_root=repo_root,
            candidates_dir=candidates_dir,
            archive_path=archive_path,
            max_diff_lines=max_diff_lines,
            full_e2e=full_e2e,
        )
        ev["iter"] = idx + 1
        ev["provider"] = llm_res.get("provider", "unknown")
        results.append(ev)

    return {"ok": True, "target": norm_target, "iterations": results}


def promote_run(
    run_id: str,
    *,
    repo_root: Path = REPO_ROOT,
    candidates_dir: Path = CANDIDATES_DIR,
) -> dict[str, Any]:
    """Apply an ACCEPTED candidate's diff.patch cleanly to the repo."""
    run_dir = candidates_dir / run_id
    mf_path = run_dir / "manifest.json"
    patch_path = run_dir / "diff.patch"
    if not mf_path.exists() or not patch_path.exists():
        return {"ok": False, "error": f"run_not_found:{run_id}"}
    mf = fast_json.loads(mf_path.read_text(encoding="utf-8"))
    if mf.get("decision") != "ACCEPTED":
        return {"ok": False, "error": f"run_not_accepted:{mf.get('decision')}"}
    chk = _run_cmd(["git", "apply", "--check", str(patch_path)], cwd=repo_root, timeout=15)
    if chk["rc"] != 0:
        return {"ok": False, "error": f"patch_conflict:{chk['stderr'].strip()}"}
    ap = _run_cmd(["git", "apply", str(patch_path)], cwd=repo_root, timeout=15)
    if ap["rc"] != 0:
        return {"ok": False, "error": f"apply_failed:{ap['stderr'].strip()}"}
    return {"ok": True, "promoted": run_id, "files": mf.get("safety", {}).get("touched_files", [])}


def get_status(
    *,
    candidates_dir: Path = CANDIDATES_DIR,
    archive_path: Path = ARCHIVE_PATH,
) -> dict[str, Any]:
    runs: list[dict[str, Any]] = []
    if candidates_dir.exists():
        for d in sorted(candidates_dir.iterdir(), key=lambda p: p.name):
            if not d.is_dir() or not re.fullmatch(r"run_\d+", d.name):
                continue
            mf = fast_json.loads((d / "manifest.json").read_text(encoding="utf-8")) if (d / "manifest.json").exists() else {}
            sc = fast_json.loads((d / "score.json").read_text(encoding="utf-8")) if (d / "score.json").exists() else {}
            runs.append({
                "run_id": d.name,
                "decision": mf.get("decision"),
                "reason": mf.get("reason"),
                "fitness": sc.get("fitness"),
                "held_out_ok": sc.get("held_out_ok"),
                "ruff_errors": sc.get("ruff_errors"),
                "import_ms": sc.get("import_ms"),
                "weaknesses": sc.get("weaknesses", []),
            })
    arch = MAPElitesArchive(archive_path, axis_x_name="simplicity", axis_y_name="cleanliness")
    return {
        "candidates_dir": str(candidates_dir),
        "total_runs": len(runs),
        "accepted_runs": sum(1 for r in runs if r.get("decision") == "ACCEPTED"),
        "best_elite": arch.best_overall(),
        "archive_summary": arch.summary(),
        "recent_runs": runs[-10:],
    }


def main_outer_loop(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omega outer-loop", description="Meta-Harness / Self-Harness Outer Loop")
    sub = parser.add_subparsers(dest="action")

    p_mine = sub.add_parser("mine", help="Run Stage 1 weakness mining + baseline evaluation")
    p_mine.add_argument("--full-e2e", action="store_true", help="Include full omega e2e gate")

    p_eval = sub.add_parser("eval", help="Validate a unified diff patch in an isolated git worktree")
    p_eval.add_argument("--patch", required=True, help="Path to unified diff patch file")
    p_eval.add_argument("--hypothesis", default="manual_patch_candidate")
    p_eval.add_argument("--max-diff-lines", type=int, default=DEFAULT_MAX_DIFF_LINES)
    p_eval.add_argument("--full-e2e", action="store_true")

    p_run = sub.add_parser("run", help="Run full LLM-proposed outer loop on a target file")
    p_run.add_argument("--target", required=True, help="Repo-relative path to target .py file")
    p_run.add_argument("--iters", type=int, default=1)
    p_run.add_argument("--max-diff-lines", type=int, default=DEFAULT_MAX_DIFF_LINES)
    p_run.add_argument("--full-e2e", action="store_true")

    p_prom = sub.add_parser("promote", help="Apply an ACCEPTED candidate patch to the repo")
    p_prom.add_argument("run_id", help="Run ID (e.g. run_001)")

    sub.add_parser("status", help="Show candidate history and MAP-Elites archive")

    args = parser.parse_args(argv or ["status"])
    if args.action == "mine":
        out = mine_baseline(full_e2e=args.full_e2e)
    elif args.action == "eval":
        diff_text = Path(args.patch).read_text(encoding="utf-8")
        out = evaluate_patch_candidate(
            diff_text,
            hypothesis=args.hypothesis,
            max_diff_lines=args.max_diff_lines,
            full_e2e=args.full_e2e,
        )
    elif args.action == "run":
        out = run_llm_outer_loop(
            args.target,
            iters=args.iters,
            max_diff_lines=args.max_diff_lines,
            full_e2e=args.full_e2e,
        )
    elif args.action == "promote":
        out = promote_run(args.run_id)
    else:
        out = get_status()

    print(fast_json.dumps(out, indent=2))
    return 0
