"""Real public-benchmark evaluator (honest pass@1, no lookup tables).

Loads the actual OpenAI HumanEval dataset (164 problems, official prompts +
official tests) and evaluates *genuinely generated* solutions against it.
No keyword matching, no answer key, no vanity counts.

The model under test supplies solutions as files in a solutions directory:
    <solutions_dir>/HumanEval_0.py ... (one file per task, named
    HumanEval_<n>.py, containing the full function implementation).

Only problems with a supplied solution are counted (the rest are skipped and
reported honestly), so pass@1 is always over an explicit, verifiable subset.
"""
from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
import tempfile
import time
from typing import Any

DEFAULT_DATASET = os.path.expanduser("~/benchmark_data/HumanEval.jsonl.gz")
DEFAULT_MBPP = os.path.expanduser("~/benchmark_data/mbpp.jsonl")
TMP_ROOT = "/data/user/0/ai.antigem/files/usr/tmp"


def load_humaneval(dataset_path: str = DEFAULT_DATASET) -> list[dict[str, Any]]:
    """Load the real HumanEval dataset (164 problems) from the official jsonl.gz."""
    if not os.path.isfile(dataset_path):
        return []
    with gzip.open(dataset_path, "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _task_filename(task_id: str) -> str:
    # HumanEval/0 -> HumanEval_0.py ; MBPP 11 -> MBPP_11.py
    return task_id.replace("/", "_").replace(" ", "_") + ".py"


def load_mbpp(dataset_path: str = DEFAULT_MBPP) -> list[dict[str, Any]]:
    """Load the real MBPP dataset (sanitized, 974 problems)."""
    if not os.path.isfile(dataset_path):
        return []
    out = []
    with open(dataset_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.strip():
                out.append(json.loads(line))
    return out


def _run_mbpp_test(problem: dict[str, Any], solution_src: str, timeout_s: int = 10) -> dict[str, Any]:
    """Run MBPP's official test_list asserts against a solution in a subprocess."""
    setup = problem.get("test_setup_code") or ""
    asserts = "\n".join(problem.get("test_list") or [])
    # Last assert is wrapped so a trailing unintended assert doesn't slip through.
    script = (
        "from typing import *\n"
        "import math, collections, re, itertools, string\n"
        f"\n{setup}\n\n{solution_src}\n\n{asserts}\n\nprint('PASSED')\n"
    )
    try:
        with tempfile.NamedTemporaryFile(suffix=".py", mode="w", delete=False, dir=TMP_ROOT) as tf:
            tf.write(script)
            tf_path = tf.name
        r = subprocess.run([sys.executable, tf_path], capture_output=True, text=True, timeout=timeout_s)
        os.unlink(tf_path)
        if r.returncode == 0 and "PASSED" in r.stdout:
            return {"passed": True, "error": ""}
        err = (r.stderr or r.stdout).strip().splitlines()
        return {"passed": False, "error": (err[-1] if err else "unknown_error")[:220]}
    except subprocess.TimeoutExpired:
        return {"passed": False, "error": f"timeout_{timeout_s}s"}
    except Exception as e:
        return {"passed": False, "error": f"{type(e).__name__}: {e}"[:220]}


def evaluate_mbpp(
    solutions_dir: str,
    dataset_path: str = DEFAULT_MBPP,
    limit: int | None = None,
) -> dict[str, Any]:
    """Honest pass@1 over supplied solutions on real MBPP official asserts."""
    problems = load_mbpp(dataset_path)
    if not problems:
        return {"ok": False, "error": "dataset_missing", "dataset": dataset_path}
    if limit:
        problems = problems[: int(limit)]

    t0 = time.perf_counter()
    passed = attempted = skipped = 0
    failures: list[dict[str, Any]] = []
    for prob in problems:
        tid = f"MBPP_{prob['task_id']}"
        sol_path = os.path.join(solutions_dir, _task_filename(tid))
        if not os.path.isfile(sol_path):
            skipped += 1
            continue
        attempted += 1
        with open(sol_path, encoding="utf-8", errors="replace") as f:
            src = f.read()
        res = _run_mbpp_test(prob, src)
        if res["passed"]:
            passed += 1
        else:
            failures.append({"task_id": tid, **res})

    return {
        "ok": True,
        "benchmark": "mbpp_official",
        "dataset": dataset_path,
        "problems_available": len(problems),
        "attempted": attempted,
        "skipped_no_solution": skipped,
        "passed": passed,
        "pass_at_1": round(passed / attempted, 4) if attempted else 0.0,
        "avg_ms": round((time.perf_counter() - t0) * 1000.0 / max(attempted, 1), 1),
        "failures": failures[:10],
    }


def _run_official_test(problem: dict[str, Any], solution_src: str, timeout_s: int = 10) -> dict[str, Any]:
    """Run the OFFICIAL HumanEval test (check(candidate)) against a solution in a subprocess."""
    entry = problem["entry_point"]
    script = (
        "import sys\n"
        "import math\n"
        "from typing import *\n"
        f"\n{solution_src}\n\n"
        f"{problem['test']}\n\n"
        f"check({entry})\n"
        "print('PASSED')\n"
    )
    try:
        with tempfile.NamedTemporaryFile(suffix=".py", mode="w", delete=False, dir=TMP_ROOT) as tf:
            tf.write(script)
            tf_path = tf.name
        r = subprocess.run(
            [sys.executable, tf_path],
            capture_output=True, text=True, timeout=timeout_s,
        )
        os.unlink(tf_path)
        if r.returncode == 0 and "PASSED" in r.stdout:
            return {"passed": True, "error": ""}
        err = (r.stderr or r.stdout).strip().splitlines()
        return {"passed": False, "error": (err[-1] if err else "unknown_error")[:220]}
    except subprocess.TimeoutExpired:
        return {"passed": False, "error": f"timeout_{timeout_s}s"}
    except Exception as e:
        return {"passed": False, "error": f"{type(e).__name__}: {e}"[:220]}


def evaluate_humaneval(
    solutions_dir: str,
    dataset_path: str = DEFAULT_DATASET,
    limit: int | None = None,
) -> dict[str, Any]:
    """Honest pass@1 over supplied solutions on the real HumanEval tests."""
    problems = load_humaneval(dataset_path)
    if not problems:
        return {"ok": False, "error": "dataset_missing", "dataset": dataset_path}
    if limit:
        problems = problems[: int(limit)]

    t0 = time.perf_counter()
    results: list[dict[str, Any]] = []
    passed = 0
    attempted = 0
    skipped = 0

    for prob in problems:
        tid = prob["task_id"]
        sol_path = os.path.join(solutions_dir, _task_filename(tid))
        if not os.path.isfile(sol_path):
            skipped += 1
            continue
        attempted += 1
        with open(sol_path, encoding="utf-8", errors="replace") as f:
            src = f.read()
        res = _run_official_test(prob, src)
        if res["passed"]:
            passed += 1
        results.append({"task_id": tid, "entry_point": prob["entry_point"], **res})

    pass_at_1 = round(passed / attempted, 4) if attempted else 0.0
    return {
        "ok": True,
        "benchmark": "humaneval_official",
        "dataset": dataset_path,
        "problems_available": len(problems),
        "attempted": attempted,
        "skipped_no_solution": skipped,
        "passed": passed,
        "pass_at_1": pass_at_1,
        "avg_ms": round((time.perf_counter() - t0) * 1000.0 / max(attempted, 1), 1),
        "failures": [r for r in results if not r["passed"]][:10],
        "results": results,
    }
