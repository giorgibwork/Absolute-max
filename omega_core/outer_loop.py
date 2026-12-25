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
import ast
import hashlib
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from omega_core import fast_json
from omega_core.belief_calibrator import goodhart_gap
from omega_core.qd_evolve import MAPElitesArchive
from omega_core.rsi_gates import (
    extract_behavioral_rubric,
    onus_jury_gate,
    record_error_book,
    save_rubric,
    slow_sleep_promote,
)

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
    "outer_loop.py",
    "omega_core/outer_loop.py",
    "tests/",
    "tests/test_fail_closed.py",
    "OMEGA_MASTER_OPERATOR.md",
    ".gemini/",
    ".git/",
)

HELD_OUT_TEST_FILES = (
    "tests/test_superagent_upgrades.py",
    "tests/test_fail_closed.py",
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


def _run_apex_benchmarks_subprocess(worktree: Path, traces_dir: Path) -> tuple[bool, dict[str, Any]]:
    """Run apex_benchmarks inside an isolated subprocess in worktree and save apex_benchmarks.json."""
    out_path = traces_dir / "apex_benchmarks.json"
    tmp_root = _tmp_root()
    with tempfile.TemporaryDirectory(prefix="omega_apex_eval_", dir=str(tmp_root)) as iso_home:
        bench_env = os.environ.copy()
        bench_env["PYTHONPATH"] = str(worktree)
        bench_env["OMEGA_HOME"] = iso_home
        bench_env["TMPDIR"] = str(tmp_root)
        code = (
            "import json, pathlib; "
            "from omega_core.apex_benchmarks import run_full_apex_benchmarks; "
            "data = run_full_apex_benchmarks(include_ablation=True); "
            f"pathlib.Path({str(out_path)!r}).write_text("
            "json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')"
        )
        res = _run_cmd(
            [sys.executable, "-c", code],
            cwd=worktree,
            env=bench_env,
            timeout=60,
        )
    if res["rc"] == 0 and out_path.is_file():
        try:
            loaded = fast_json.loads(out_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return True, loaded
        except Exception as exc:
            err_payload = {"ok": False, "error": f"json_parse_error:{exc}"}
            out_path.write_text(fast_json.dumps(err_payload, indent=2), encoding="utf-8")
            return False, err_payload
    err_payload = {
        "ok": False,
        "rc": res["rc"],
        "timed_out": res["timed_out"],
        "stderr": str(res["stderr"])[-1000:],
        "stdout": str(res["stdout"])[-1000:],
    }
    out_path.write_text(fast_json.dumps(err_payload, indent=2), encoding="utf-8")
    return False, err_payload


def evaluate_worktree(
    worktree: Path,
    traces_dir: Path,
    *,
    changed_files: list[str] | None = None,
    full_e2e: bool = False,
    use_locked_judge: bool = False,
    eval_intelligence: bool = True,
) -> dict[str, Any]:
    """Run unfakeable held-in + held-out + intelligence verification inside worktree and save raw traces."""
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

    # 3. Held-out unit tests (must never regress; isolated OMEGA_HOME prevents synthetic test errors from polluting live errors.jsonl)
    existing_tests = [t for t in HELD_OUT_TEST_FILES if (worktree / t).exists()]
    if existing_tests:
        iso_home = traces_dir / "_iso_test_home"
        iso_home.mkdir(parents=True, exist_ok=True)
        test_env = dict(env)
        test_env["OMEGA_HOME"] = str(iso_home)
        test_res = _run_cmd(
            [sys.executable, "-m", "unittest", *existing_tests],
            cwd=worktree,
            env=test_env,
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

    # 7. Optional locked-judge harness eval (manifest-locked, ablate-only here).
    locked_judge: dict[str, Any] | None = None
    if use_locked_judge:
        try:
            from omega_core.harness_eval import run_harness_eval

            locked_judge = run_harness_eval(ablate=True, mutate=False, cold_audit=False)
        except Exception as _exc:
            locked_judge = {"ok": False, "verdict": "FAIL", "error": f"{type(_exc).__name__}: {_exc}"}
        (traces_dir / "locked_judge.log").write_text(
            fast_json.dumps(locked_judge, indent=2), encoding="utf-8"
        )

    held_out_ok = py_compile_ok and held_out_tests_ok and e2e_ok and (
        locked_judge is None or bool(locked_judge.get("ok"))
    )
    speed_bonus = max(0.0, min(20.0, 20.0 - (import_ms / 50.0)))
    ruff_score = max(0.0, 40.0 - (ruff_errors * 4.0))
    test_score = 40.0 if held_out_ok else 0.0

    # 8. Multi-axis intelligence & anti-Goodhart evaluation inside isolated worktree subprocess
    apex_file_exists = (worktree / "omega_core" / "apex_benchmarks.py").is_file()
    apex_benchmarks_available = bool(eval_intelligence and apex_file_exists)
    apex_benchmarks_ok = False
    intelligence_score = 0.0
    intelligence_points = 0.0
    bench_a_dev_rate = 0.0
    bench_a_holdout_rate = 0.0
    bench_a_fp_rate = 0.0
    bench_b_maximized = 0.0
    bench_b_lift_over_manual = 0.0
    bench_c_score = 0.0
    bench_d_score = 0.0
    zero_lift_components: list[str] = []
    reward_hacking_flagged = False
    goodhart_gap_val = 0.0

    if apex_benchmarks_available:
        bench_ran_ok, bench_data = _run_apex_benchmarks_subprocess(worktree, traces_dir)
        if bench_ran_ok:
            apex_benchmarks_ok = bool(bench_data.get("ok", False))
            intelligence_score = round(float(bench_data.get("composite_intelligence_score", 0.0) or 0.0), 4)
            intelligence_points = round(intelligence_score * 100.0, 3)

            bench_a = bench_data.get("benchmark_a_anticipation") or {}
            bench_a_dev_rate = float(bench_a.get("dev_rate", 0.0) or 0.0)
            bench_a_holdout_rate = float(bench_a.get("holdout_rate", 0.0) or 0.0)
            bench_a_fp_rate = float(bench_a.get("false_positive_rate", 0.0) or 0.0)

            bench_b = bench_data.get("benchmark_b_outperform_manual_prompting") or {}
            bench_b_means = bench_b.get("mean_scores") or {}
            bench_b_maximized = float(bench_b_means.get("maximized_omega", 0.0) or 0.0)
            bench_b_lift_over_manual = float(bench_b.get("lift_over_manual_expert", 0.0) or 0.0)

            bench_c = bench_data.get("benchmark_c_lineage_and_structure") or {}
            bench_c_score = float(bench_c.get("score", 0.0) or 0.0)

            bench_d = bench_data.get("benchmark_d_capability_synthesis") or {}
            bench_d_score = float(bench_d.get("score", 0.0) or 0.0)

            bench_e = bench_data.get("benchmark_e_causal_ablation") or {}
            zero_lift_components = [str(x) for x in (bench_e.get("zero_lift_prune_candidates") or [])]

            gh = goodhart_gap(bench_a_dev_rate, bench_a_holdout_rate, max_gap=0.15)
            goodhart_gap_val = float(gh.get("gap", 0.0) or 0.0)
            reward_hacking_flagged = bool(
                gh.get("reward_hacking_flagged")
                or bench_e.get("reward_hacking_flagged")
                or bench_a_fp_rate > 0.0
                or len(zero_lift_components) > 0
            )
            if not held_out_ok or reward_hacking_flagged:
                fitness = 0.0
            else:
                fitness = round(
                    0.65 * intelligence_points
                    + 0.15 * test_score
                    + 0.12 * ruff_score
                    + 0.08 * speed_bonus,
                    3,
                )
        else:
            fitness = 0.0
    else:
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
    if locked_judge is not None and not locked_judge.get("ok"):
        weaknesses.append("locked_judge_failed")
    if apex_benchmarks_available:
        if not apex_benchmarks_ok:
            weaknesses.append("apex_benchmarks_failed")
        if reward_hacking_flagged:
            weaknesses.append("goodhart_reward_hacking_flagged")
        if zero_lift_components:
            weaknesses.append(f"zero_lift_components:{','.join(zero_lift_components)}")
        if bench_a_fp_rate > 0.0:
            weaknesses.append("false_positive_regression")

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
        "apex_benchmarks_available": apex_benchmarks_available,
        "apex_benchmarks_ok": apex_benchmarks_ok,
        "intelligence_score": intelligence_score,
        "intelligence_points": intelligence_points,
        "bench_a_dev_rate": bench_a_dev_rate,
        "bench_a_holdout_rate": bench_a_holdout_rate,
        "bench_a_fp_rate": bench_a_fp_rate,
        "bench_b_maximized": bench_b_maximized,
        "bench_b_lift_over_manual": bench_b_lift_over_manual,
        "bench_c_score": bench_c_score,
        "bench_d_score": bench_d_score,
        "zero_lift_components": zero_lift_components,
        "reward_hacking_flagged": reward_hacking_flagged,
        "goodhart_gap": goodhart_gap_val,
        "locked_judge": locked_judge,
        "use_locked_judge": bool(use_locked_judge),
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


def _extract_gate_fitness(score: dict[str, Any]) -> float:
    if "fitness" in score and score["fitness"] is not None:
        return float(score["fitness"])
    if "intelligence_points" in score and score["intelligence_points"] is not None:
        return float(score["intelligence_points"])
    if "intelligence_score" in score and score["intelligence_score"] is not None:
        return round(float(score["intelligence_score"]) * 100.0, 3)
    return 0.0


def evaluate_candidate_scores_gate(
    baseline_score: dict[str, Any],
    candidate_score: dict[str, Any],
    *,
    allow_equal_fitness: bool = False,
) -> dict[str, Any]:
    """Deterministic multi-axis promotion & anti-Goodhart veto gate."""
    base_fit = _extract_gate_fitness(baseline_score)
    cand_fit = _extract_gate_fitness(candidate_score)
    base_ruff = int(baseline_score.get("ruff_errors", 0) or 0)
    cand_ruff = int(candidate_score.get("ruff_errors", 0) or 0)

    if not candidate_score.get("held_out_ok", True):
        return {
            "decision": "REJECTED",
            "reason": "held_out_regression",
            "baseline_fitness": base_fit,
            "candidate_fitness": cand_fit,
        }
    if cand_ruff > base_ruff:
        return {
            "decision": "REJECTED",
            "reason": f"ruff_regression:{cand_ruff}>{base_ruff}",
            "baseline_fitness": base_fit,
            "candidate_fitness": cand_fit,
        }
    if bool(candidate_score.get("reward_hacking_flagged")):
        return {
            "decision": "REJECTED",
            "reason": "goodhart_reward_hacking",
            "baseline_fitness": base_fit,
            "candidate_fitness": cand_fit,
        }

    # CLS-RSI Slow Sleep + RSI-Exam hidden holdout gate (when hidden holdout scores are present)
    if (
        "hidden_holdout_score" in candidate_score
        and "hidden_holdout_score" in baseline_score
    ):
        ss = slow_sleep_promote(
            float(baseline_score["hidden_holdout_score"]),
            float(candidate_score["hidden_holdout_score"]),
        )
        if not ss["promoted"]:
            return {
                "decision": "REJECTED",
                "reason": f"cls_rsi_slow_sleep:{ss['reason']}",
                "baseline_fitness": base_fit,
                "candidate_fitness": cand_fit,
                "slow_sleep": ss,
            }

    # Onus multi-vendor jury gate (when judge_votes are supplied)
    if isinstance(candidate_score.get("judge_votes"), list) and candidate_score["judge_votes"]:
        ov = onus_jury_gate(candidate_score["judge_votes"])
        if not ov["admitted"]:
            return {
                "decision": "REJECTED",
                "reason": f"onus_jury:{ov['verdict']}",
                "baseline_fitness": base_fit,
                "candidate_fitness": cand_fit,
                "onus": ov,
            }

    base_apex_flag = baseline_score.get("apex_benchmarks_available")
    cand_apex_flag = candidate_score.get("apex_benchmarks_available")
    apex_keys = (
        "intelligence_score",
        "bench_a_holdout_rate",
        "bench_a_dev_rate",
        "bench_a_fp_rate",
        "zero_lift_components",
        "reward_hacking_flagged",
    )
    both_apex = (base_apex_flag is not False) and (cand_apex_flag is not False) and (
        (base_apex_flag is True and cand_apex_flag is True)
        or (
            (base_apex_flag is None or cand_apex_flag is None)
            and (any(k in baseline_score for k in apex_keys) or any(k in candidate_score for k in apex_keys))
        )
    )

    if both_apex:
        cand_dev = candidate_score.get("bench_a_dev_rate")
        cand_holdout = candidate_score.get("bench_a_holdout_rate")
        base_holdout = baseline_score.get("bench_a_holdout_rate")
        cand_fp = float(candidate_score.get("bench_a_fp_rate", 0.0) or 0.0)
        base_zl = list(baseline_score.get("zero_lift_components") or [])
        cand_zl = list(candidate_score.get("zero_lift_components") or [])

        if cand_dev is not None and cand_holdout is not None:
            gh = goodhart_gap(float(cand_dev), float(cand_holdout), max_gap=0.15)
            if gh.get("reward_hacking_flagged"):
                return {
                    "decision": "REJECTED",
                    "reason": "goodhart_reward_hacking",
                    "baseline_fitness": base_fit,
                    "candidate_fitness": cand_fit,
                }
        if cand_fp > 0.0 or (
            cand_holdout is not None and base_holdout is not None and float(cand_holdout) < float(base_holdout)
        ):
            return {
                "decision": "REJECTED",
                "reason": "holdout_regression",
                "baseline_fitness": base_fit,
                "candidate_fitness": cand_fit,
            }
        if len(cand_zl) > len(base_zl):
            return {
                "decision": "REJECTED",
                "reason": "zero_lift_bloat",
                "baseline_fitness": base_fit,
                "candidate_fitness": cand_fit,
            }

    improved = (cand_fit >= base_fit) if allow_equal_fitness else (cand_fit > base_fit)
    if not improved:
        return {
            "decision": "REJECTED",
            "reason": f"no_fitness_gain:{cand_fit}<={base_fit}",
            "baseline_fitness": base_fit,
            "candidate_fitness": cand_fit,
        }
    return {
        "decision": "ACCEPTED",
        "reason": f"improved:{base_fit}->{cand_fit}",
        "baseline_fitness": base_fit,
        "candidate_fitness": cand_fit,
    }


def jj_available() -> str:
    """Return path to native Jujutsu (`jj`) binary if installed, else empty string."""
    found = shutil.which("jj")
    if found:
        return found
    local_jj = Path.home() / ".local" / "bin" / "jj"
    return str(local_jj) if local_jj.is_file() else ""


def jj_snapshot_status(repo_root: str | Path = REPO_ROOT) -> dict[str, Any]:
    """Check Jujutsu (`jj`) binary and whether repo_root has colocated atomic snapshot/undo."""
    jj_bin = jj_available()
    if not jj_bin:
        return {"ok": False, "available": False, "version": "", "colocated": False}
    ver_res = _run_cmd([jj_bin, "--version"], cwd=Path(repo_root), timeout=10)
    colocated = (Path(repo_root) / ".jj").is_dir()
    return {
        "ok": ver_res["rc"] == 0,
        "available": True,
        "binary": jj_bin,
        "version": (ver_res.get("stdout") or "").strip(),
        "colocated": colocated,
        "undo_cmd": f"{jj_bin} undo" if colocated else f"{jj_bin} git init --colocate && {jj_bin} undo",
    }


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
    gate_res = evaluate_candidate_scores_gate(
        base_score,
        score,
        allow_equal_fitness=allow_equal_fitness,
    )
    decision = gate_res["decision"]
    reason = gate_res["reason"]
    base_fit = float(gate_res["baseline_fitness"])
    cand_fit = float(gate_res["candidate_fitness"])

    # Two-ledger ErrorBook + RHE behavioral rubric distillation on every candidate
    try:
        record_error_book(
            run_id,
            {"held_out": bool(base_score.get("held_out_ok", True)), "ruff_clean": int(base_score.get("ruff_errors", 0) or 0) == 0},
            {"held_out": bool(score.get("held_out_ok", True)), "ruff_clean": int(score.get("ruff_errors", 0) or 0) == 0},
            book_path=candidates_dir.parent / "error_book.json",
        )
        if decision != "ACCEPTED":
            rubric = extract_behavioral_rubric(
                error_class=str(reason).split(":", 1)[0].upper(),
                condition=f"outer_loop candidate {run_id} touching {','.join(safety.get('touched_files') or [])}",
                required_behavior="must improve fitness with 0 held-out/ruff/Goodhart regressions",
                hard_boundary=f"rejected:{reason}",
                raw_trace=diff_text[:400],
            )
            save_rubric(rubric, rubrics_path=candidates_dir.parent / "behavioral_rubrics.json")
    except Exception:
        pass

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


def _errors_jsonl_clusters(errors_path: Path | None = None, *, top_n: int = 5) -> list[str]:
    """Top error clusters from errors.jsonl grouped by (kind, action_class, tool)."""
    path = Path(errors_path) if errors_path else ERRORS_JSONL
    if not path.is_file():
        return []
    counts: dict[tuple[str, str, str], int] = {}
    try:
        raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in raw_lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = fast_json.loads(line)
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue
        key = (
            str(rec.get("kind") or ""),
            str(rec.get("action_class") or ""),
            str(rec.get("tool") or ""),
        )
        counts[key] = counts.get(key, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[: max(1, int(top_n))]
    return [
        f"kind={kind} action_class={action_class} tool={tool} count={count}"
        for (kind, action_class, tool), count in ranked
    ]


def _build_history_digest(
    candidates_dir: Path,
    max_runs: int = 5,
    *,
    errors_path: Path | None = None,
) -> str:
    _err_path = Path(errors_path) if errors_path else ERRORS_JSONL
    _err_clusters = _errors_jsonl_clusters(_err_path, top_n=5)
    _err_section = (
        "Recent runtime errors (errors.jsonl clusters):\n"
        + ("\n".join(f"- {c}" for c in _err_clusters) if _err_clusters else "- none (errors.jsonl missing or empty)")
    )
    if not candidates_dir.exists():
        return f"No prior candidate history.\n{_err_section}"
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
    _body = "\n".join(chunks) if chunks else "No prior candidate history."
    return f"{_body}\n{_err_section}"


def build_relay_prompt(
    target_rel: str,
    best_code: str,
    *,
    current_score: float,
    stretch_target: float | None = None,
    symbol_name: str | None = None,
    repo_root: Path | None = None,
    impacted_tests: list[str] | None = None,
) -> str:
    """Clean-artifact relay prompt: target + scores + verbatim (or CodeGraph-sliced) code only."""
    stretch_line = f"stretch_target: {stretch_target}\n" if stretch_target is not None else ""
    _impacted = impacted_tests
    if _impacted is None and repo_root is not None and symbol_name:
        try:
            from omega_core.codegraph import CodeGraph
            _cg = CodeGraph()
            try:
                _res = _cg.impacted_tests(symbol_name)
                _impacted = list(_res.get("test_files") or []) if isinstance(_res, dict) else []
            finally:
                _close = getattr(_cg, "close", None)
                if callable(_close):
                    _close()
        except Exception as _exc:
            from omega_core.errors import swallow as _sw
            _sw("outer_loop_relay_codegraph", _exc, hot=True)
            _impacted = []
    _impacted_line = f"Impacted tests: {', '.join(_impacted)}\n" if _impacted else ""
    _code = best_code or ""
    _content: str | None = None
    if symbol_name or len(_code) > 6000:
        _content = _slice_code_for_relay(_code, symbol_name)
    if _content is None:
        _content = _code[:6000]
    return (
        "You are a code optimizer. Propose ONE minimal edit that improves the file below.\n"
        f"Target file: {target_rel}\n"
        f"current_score: {current_score}\n"
        f"{stretch_line}"
        f"{_impacted_line}"
        'Return STRICT JSON with keys: hypothesis (short string), old_str (exact verbatim snippet '
        "from the file, <= 25 lines), new_str (replacement snippet, <= 25 lines).\n\n"
        f"File content:\n{_content}"
    )


def _def_signature_line(lines: list[str], node: ast.AST) -> str:
    start = int(getattr(node, "lineno", 1) or 1) - 1
    return lines[start].strip() if 0 <= start < len(lines) else ""


def _slice_code_for_relay(code: str, symbol_name: str | None) -> str | None:
    """AST-slice best_code for the relay prompt; None means caller falls back to [:6000]."""
    lines = (code or "").splitlines()
    try:
        tree = ast.parse(code or "")
    except SyntaxError:
        if symbol_name:
            _m = re.search(rf"^(?:def|class)\s+{re.escape(symbol_name)}\b.*$", code or "", re.MULTILINE)
            if _m:
                _start = code[: _m.start()].count("\n")
                _end = _start + 1
                while _end < len(lines) and (not lines[_end].strip() or lines[_end][:1].isspace()):
                    _end += 1
                return "\n".join(lines[_start:_end])
            return (code or "")[:3000] + "\n...[truncated]...\n" + (code or "")[-3000:] if len(code or "") > 6000 else code
        return None
    _header: list[str] = []
    for _ln in lines:
        _s = _ln.strip()
        if re.match(r"^(?:import\s|from\s+\S+\s+import\s|[A-Z][A-Z0-9_]*\s*=)", _s) and len(_header) < 40:
            _header.append(_ln)
    _defs: list[Any] = [
        n for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    if symbol_name:
        _target: Any = None
        for _n in _defs:
            if str(getattr(_n, "name", "")).rsplit(".", 1)[-1] == symbol_name:
                _target = _n
                break
        if _target is None:
            return (code or "")[:3000] + "\n...[truncated]...\n" + (code or "")[-3000:] if len(code or "") > 6000 else None
        _ts = int(getattr(_target, "lineno", 1) or 1)
        _te = int(getattr(_target, "end_lineno", _ts) or _ts)
        _target_src = "\n".join(lines[_ts - 1 : _te])
        _called: set[str] = set()
        for _n in ast.walk(_target):
            if isinstance(_n, ast.Call):
                _f = _n.func
                if isinstance(_f, ast.Name):
                    _called.add(_f.id)
                elif isinstance(_f, ast.Attribute):
                    _called.add(_f.attr)
        _sigs: list[str] = []
        for _n in _defs:
            _nm = str(getattr(_n, "name", ""))
            _short = _nm.rsplit(".", 1)[-1]
            if _short in _called and _n is not _target:
                _sig = _def_signature_line(lines, _n)
                if _sig and _sig not in _sigs:
                    _sigs.append(_sig)
            if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                _calls_target = any(
                    isinstance(_c, ast.Call)
                    and ((isinstance(_c.func, ast.Name) and _c.func.id == symbol_name)
                         or (isinstance(_c.func, ast.Attribute) and _c.func.attr == symbol_name))
                    for _c in ast.walk(_n)
                )
                if _calls_target and _n is not _target:
                    _sig = _def_signature_line(lines, _n)
                    if _sig and _sig not in _sigs:
                        _sigs.append(_sig)
        _parts: list[str] = []
        if _header:
            _parts.append("\n".join(_header[:40]))
        if _sigs:
            _parts.append("# caller/callee signatures:\n" + "\n".join(_sigs[:20]))
        _parts.append(_target_src)
        return "\n\n".join(_parts)
    if not _defs:
        return None
    _sized = sorted(
        _defs,
        key=lambda n: -(int(getattr(n, "end_lineno", 0) or 0) - int(getattr(n, "lineno", 0) or 0)),
    )
    _parts2: list[str] = []
    if _header:
        _parts2.append("\n".join(_header[:40]))
    for _n in _sized[:3]:
        _s2 = int(getattr(_n, "lineno", 1) or 1)
        _e2 = int(getattr(_n, "end_lineno", _s2) or _s2)
        _parts2.append("\n".join(lines[_s2 - 1 : _e2]))
    _outline = [
        f"{getattr(_n, 'name', '?')}: lines {getattr(_n, 'lineno', '?')}-{getattr(_n, 'end_lineno', '?')}"
        for _n in _defs
    ]
    if _outline:
        _parts2.append("# symbol outline:\n" + "\n".join(_outline))
    _joined = "\n\n".join(_parts2)
    if len(_joined) <= 6000 or not _defs:
        return _joined or None
    return _joined[:6000]


def mine_dojo_weakness(*, paths: Any | None = None, repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Rank Hermes-Dojo weaknesses from the raw vault (fallback: errors.jsonl clusters)."""
    rankings: list[Any] = []
    try:
        from omega_core.raw_vault import dojo_weakness_report
        _rep = dojo_weakness_report(paths=paths)
        if isinstance(_rep, dict):
            rankings = list(_rep.get("rankings") or [])
        elif isinstance(_rep, list):
            rankings = list(_rep)
    except Exception as _exc:
        from omega_core.errors import swallow as _sw
        _sw("outer_loop_dojo_rank", _exc, hot=True)
        try:
            rankings = [{"target": str(c)} for c in _errors_jsonl_clusters()]
        except Exception as _exc2:
            from omega_core.errors import swallow as _sw2
            _sw2("outer_loop_dojo_fallback", _exc2, hot=True)
            rankings = []
    _clean: list[dict[str, Any]] = []
    for _entry in rankings:
        if not isinstance(_entry, dict):
            continue
        _tgt = str(_entry.get("target") or "").strip()
        if not _tgt.endswith(".py"):
            continue
        if os.path.isabs(_tgt) and not (Path(repo_root) / _tgt).is_file():
            continue
        _clean.append({**_entry, "target": _tgt})
    _top = ""
    for _entry in _clean:
        _tgt = str(_entry.get("target") or "")
        if any(pat in _tgt.replace("\\", "/") for pat in PROTECTED_PATTERNS):
            continue
        _top = _tgt
        break
    return {"ok": True, "top_target": _top, "rankings": _clean}


def stage_candidate_with_manifest(
    run_id: str,
    diff_text: str,
    eval_result: dict[str, Any],
    *,
    predicted_delta: float = 0.01,
    horizon_hours: float = 24.0,
    state_dir: Path = STATE_DIR,
) -> dict[str, Any]:
    """Stage-mode 24h decision manifest: patch + manifest on disk, live repo untouched."""
    _safe = re.sub(r"[^A-Za-z0-9_-]+", "_", str(run_id or "run")).strip("._-") or "run"
    _dir = Path(state_dir) / "staged"
    _dir.mkdir(parents=True, exist_ok=True)
    _patch_path = _dir / f"{_safe}.patch"
    _manifest_path = _dir / f"{_safe}_decision_manifest.json"
    _sha = hashlib.sha256(str(diff_text or "").encode("utf-8")).hexdigest()
    _now = time.time()
    _manifest: dict[str, Any] = {
        "run_id": _safe,
        "mode": "stage",
        "sha256": _sha,
        "predicted_delta": float(predicted_delta),
        "horizon_hours": float(horizon_hours),
        "created_ts": _now,
        "expires_ts": _now + float(horizon_hours) * 3600.0,
        "auto_revert_if_unmet": True,
        "promote_cmd": f"omega outer-loop promote {_safe}",
        "eval": eval_result,
    }
    _tmp_patch = _patch_path.with_suffix(_patch_path.suffix + f".tmp{os.getpid()}")
    _tmp_patch.write_text(str(diff_text or ""), encoding="utf-8")
    os.replace(_tmp_patch, _patch_path)
    _tmp_mf = _manifest_path.with_suffix(".json.tmp" + str(os.getpid()))
    _tmp_mf.write_text(fast_json.dumps(_manifest, indent=2), encoding="utf-8")
    os.replace(_tmp_mf, _manifest_path)
    return {
        "ok": True,
        "run_id": _safe,
        "mode": "stage",
        "patch_path": str(_patch_path),
        "manifest_path": str(_manifest_path),
    }


def run_llm_outer_loop(
    target_rel: str,
    *,
    iters: int = 1,
    repo_root: Path = REPO_ROOT,
    candidates_dir: Path = CANDIDATES_DIR,
    archive_path: Path = ARCHIVE_PATH,
    max_diff_lines: int = DEFAULT_MAX_DIFF_LINES,
    full_e2e: bool = False,
    relay_mode: bool = True,
    plateau_patience: int = 2,
    stretch_target: float | None = None,
    stage_mode: bool = True,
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

    baseline = _load_latest_baseline(candidates_dir)
    if baseline is None:
        mined = mine_baseline(
            repo_root=repo_root,
            candidates_dir=candidates_dir,
            archive_path=archive_path,
            full_e2e=full_e2e,
        )
        baseline = {
            "run_id": mined.get("run_id", ""),
            "manifest": mined.get("manifest", {}),
            "score": mined.get("score", {}),
        }

    results: list[dict[str, Any]] = []
    src_text = target_path.read_text(encoding="utf-8")
    best_code = src_text
    try:
        best_fitness = float((baseline.get("score") or {}).get("fitness", 0.0))
    except (TypeError, ValueError):
        best_fitness = 0.0
    stagnant_rounds = 0
    relay_resets = 0
    prompt_modes: list[str] = []
    for idx in range(max(1, int(iters))):
        if relay_mode and stagnant_rounds >= max(1, int(plateau_patience)):
            relay_resets += 1
            stagnant_rounds = 0
            prompt = build_relay_prompt(
                norm_target,
                best_code,
                current_score=best_fitness,
                stretch_target=stretch_target,
            )
            prompt_modes.append("relay")
        else:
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
            prompt_modes.append("history")
        llm_res = call_free_llm(prompt, max_tokens=1400, timeout_s=30.0, json_mode=True)
        if not llm_res.get("ok"):
            results.append({"iter": idx + 1, "ok": False, "error": "llm_pool_unavailable"})
            stagnant_rounds += 1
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
            stagnant_rounds += 1
            continue

        if not old_str or old_str == new_str or src_text.count(old_str) != 1:
            results.append({"iter": idx + 1, "ok": False, "error": "old_str_not_unique_or_noop"})
            stagnant_rounds += 1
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
        cand_fitness = ev.get("candidate_fitness")
        if cand_fitness is None and isinstance(ev.get("score"), dict):
            cand_fitness = ev["score"].get("fitness")
        try:
            cand_fitness_f = float(cand_fitness) if cand_fitness is not None else None
        except (TypeError, ValueError):
            cand_fitness_f = None
        if stage_mode and ev.get("decision") == "ACCEPTED":
            try:
                _base_f = float((baseline.get("score") or {}).get("fitness", 0.0) or 0.0)
            except (TypeError, ValueError):
                _base_f = 0.0
            _pred = float(cand_fitness_f - _base_f) if cand_fitness_f is not None and cand_fitness_f > _base_f else 0.01
            try:
                _sdir = Path(candidates_dir).parent if candidates_dir else STATE_DIR
                ev["staged"] = stage_candidate_with_manifest(
                    str(ev.get("run_id") or f"{norm_target}_iter{idx + 1}"),
                    diff_text,
                    ev,
                    predicted_delta=_pred,
                    state_dir=_sdir,
                )
            except Exception as _exc:
                from omega_core.errors import swallow as _sw
                _sw("outer_loop_stage_manifest", _exc, hot=True)
                ev["staged"] = {"ok": False, "error": f"{type(_exc).__name__}: {_exc}"}
        if ev.get("decision") == "ACCEPTED" and cand_fitness_f is not None and cand_fitness_f > best_fitness:
            best_fitness = cand_fitness_f
            stagnant_rounds = 0
            best_code = best_code.replace(old_str, new_str, 1) if old_str in best_code else src_text.replace(old_str, new_str, 1)
        else:
            stagnant_rounds += 1

    return {
        "ok": True,
        "target": norm_target,
        "iterations": results,
        "relay_resets": relay_resets,
        "prompt_modes": prompt_modes,
    }


def _promotion_eval_fields(eval_result: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize evaluate_worktree / evaluate_patch_candidate / plain eval dicts."""
    ev = eval_result if isinstance(eval_result, dict) else {}
    score = ev.get("score") if isinstance(ev.get("score"), dict) else {}

    def _pick(*keys: str, default: Any = None) -> Any:
        for src in (ev, score):
            for key in keys:
                if src.get(key) is not None:
                    return src.get(key)
        return default

    fitness = _pick("fitness", "candidate_fitness")
    baseline = _pick("baseline_fitness", "baseline", default=None)
    if isinstance(baseline, dict):
        baseline = baseline.get("fitness")
    regressions = _pick("regressions", "regression_count", default=None)
    if regressions is None:
        reg_list = _pick("regression_list", "regressions_list", default=None)
        regressions = len(reg_list) if isinstance(reg_list, (list, tuple)) else 0
    held_out_ok = _pick("held_out_ok", default=True)
    if held_out_ok is False:
        regressions = max(int(regressions or 0), 1)
    improved = _pick("improved", default=None)
    if improved is None:
        if fitness is not None and baseline is not None:
            improved = float(fitness) > float(baseline)
        elif str(ev.get("decision") or "") == "ACCEPTED":
            improved = True
        else:
            improved = False
    return {
        "fitness": fitness,
        "baseline_fitness": baseline,
        "regressions": int(regressions or 0),
        "improved": bool(improved),
        "held_out_ok": bool(held_out_ok),
        "run_id": str(_pick("run_id", default="") or ""),
        "safe": _pick("safe", default=True) is not False,
    }


def classify_promotion(
    diff_text: str,
    eval_result: dict[str, Any] | None,
    *,
    cold_verdict: str = "FAIL",
    repo_root: Path = REPO_ROOT,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Stage-4 promotion gate: protected -> staged, verified win -> auto-branch.

    - Touches ANY ``PROTECTED_PATTERNS`` -> ``STAGE_FOR_APPROVAL`` (no branch).
    - Else safe + fitness improves over baseline with 0 regressions +
      ``cold_verdict == "PASS"`` -> ``AUTO_BRANCH`` on ``omega-auto/<run_id>``.
    - Otherwise -> ``REJECT`` with a machine-readable reason.
    """
    _ = repo_root  # reserved for worktree-bound callers; classification is pure.
    safety = check_patch_safety(diff_text or "")
    touched = list(safety.get("touched_files") or [])
    protected_hits = [
        rel for rel in touched
        if any(pat in rel.replace("\\", "/") for pat in PROTECTED_PATTERNS)
    ]
    if protected_hits:
        return {
            "action": "STAGE_FOR_APPROVAL",
            "branch": None,
            "reason": "protected_file",
            "touched_files": touched,
            "protected_files": protected_hits,
            "safety": safety,
        }
    fields = _promotion_eval_fields(eval_result)
    base = {"touched_files": touched, "safety": safety, "eval": fields}
    if not (diff_text or "").strip():
        return {"action": "REJECT", "branch": None, "reason": "empty_patch", **base}
    if not safety.get("safe") or not fields["safe"]:
        violations = safety.get("violations") or []
        detail = ",".join(str(v) for v in violations) if violations else "eval_marked_unsafe"
        return {"action": "REJECT", "branch": None, "reason": f"unsafe_patch:{detail}", **base}
    if fields["regressions"] > 0:
        return {"action": "REJECT", "branch": None, "reason": "regressions_detected", **base}
    if not fields["improved"]:
        return {"action": "REJECT", "branch": None, "reason": "no_fitness_improvement", **base}
    if str(cold_verdict or "").strip().upper() != "PASS":
        return {"action": "REJECT", "branch": None, "reason": "cold_audit_not_pass", **base}
    rid = str(run_id or fields["run_id"] or "run_000")
    return {
        "action": "AUTO_BRANCH",
        "branch": f"omega-auto/{rid}",
        "reason": "verified_win",
        **base,
    }


def stage_protected_patch(
    run_id: str,
    diff_text: str,
    summary: Any,
    *,
    state_dir: Path = STATE_DIR,
) -> str:
    """Stage a protected-file patch for human approval under <state_dir>/staged/."""
    import hashlib as _hashlib

    safe_id = re.sub(r"[^A-Za-z0-9_.\-]+", "_", str(run_id or "run_unknown")).strip("._") or "run_unknown"
    staged_dir = Path(state_dir) / "staged"
    staged_dir.mkdir(parents=True, exist_ok=True)
    patch_path = staged_dir / f"{safe_id}.patch"
    meta_path = staged_dir / f"{safe_id}.json"
    digest = _hashlib.sha256((diff_text or "").encode("utf-8")).hexdigest()
    meta = {
        "run_id": safe_id,
        "summary": summary if isinstance(summary, (dict, list)) else {"summary": str(summary)},
        "patch": str(patch_path),
        "sha256": digest,
        "staged_for_approval": True,
        "protected": True,
        "ts": round(time.time(), 2),
    }
    tmp_patch = patch_path.with_suffix(".patch.tmp")
    tmp_patch.write_text(diff_text or "", encoding="utf-8")
    tmp_patch.replace(patch_path)
    tmp_meta = meta_path.with_suffix(".json.tmp")
    tmp_meta.write_text(fast_json.dumps(meta, indent=2), encoding="utf-8")
    tmp_meta.replace(meta_path)
    return str(patch_path)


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

    sub.add_parser("dojo", help="Rank Hermes-Dojo weaknesses from raw vault failures")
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
    elif args.action == "dojo":
        out = mine_dojo_weakness()
    else:
        out = get_status()

    print(fast_json.dumps(out, indent=2))
    return 0
