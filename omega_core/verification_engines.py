"""Empirical verification engines for OMEGA v21.

Implements 3 primary-source-grounded mechanical verification gates ($0, pure stdlib):
1. Measure-Then-Claim Contract (Rodrigues et al., arXiv:2611.10063v1):
   Refuses DONE claims when tracked files changed after the last raw execution proof.
2. Seeded Witness Chain + Oracle-Grading (Dearing et al., arXiv:2612.00686v1):
   Injects a 64-bit random witness token into verification runs and AST-audits test
   files to catch empty, tautological, or exception-swallowing weak oracles.
3. Hybrid Property-Based + Boundary Example + Metamorphic Testing
   (PBT-Bench arXiv:2605.15229v1; Tanaka et al., 2025; CMA arXiv:2511.18249v1):
   Zero-dependency fuzz + exact boundary + metamorphic invariance runner.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import os
import random
import secrets
import subprocess
import time
from pathlib import Path
from typing import Any
from collections.abc import Callable

HOME = Path.home()
DEFAULT_REPO_ROOT = HOME / "projects" / "Absolute-max"
DEFAULT_PROOF_FILE = HOME / ".antigem" / "state" / "measure_proof.json"

TRACKED_SUFFIXES = (".py", ".js", ".ts", ".sh", ".json")
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache"}


def compute_repo_fingerprint(repo_root: Path | None = None, *, subdirs: tuple[str, ...] = ("omega_core", "tests")) -> dict[str, Any]:
    """Deterministic SHA-256 fingerprint of all tracked source/test files."""
    root = Path(repo_root) if repo_root else DEFAULT_REPO_ROOT
    h = hashlib.sha256()
    file_count = 0
    latest_mtime = 0.0
    targets: list[Path] = []
    for sub in subdirs:
        base = root / sub
        if base.exists():
            targets.append(base)
    if not targets and root.exists():
        targets.append(root)

    files: list[Path] = []
    for base in targets:
        for fp in base.rglob("*"):
            if any(part in SKIP_DIRS for part in fp.parts):
                continue
            if fp.is_file() and fp.suffix in TRACKED_SUFFIXES:
                files.append(fp)

    for fp in sorted(set(files)):
        try:
            st = fp.stat()
            data = fp.read_bytes()
        except OSError:
            continue
        rel = str(fp.relative_to(root)) if root in fp.parents else str(fp)
        h.update(rel.encode("utf-8", errors="ignore"))
        h.update(b"\0")
        h.update(hashlib.sha256(data).digest())
        file_count += 1
        if st.st_mtime > latest_mtime:
            latest_mtime = st.st_mtime

    return {
        "repo_root": str(root),
        "fingerprint": h.hexdigest(),
        "file_count": file_count,
        "latest_mtime": round(latest_mtime, 3),
    }


def run_witnessed_proof(
    command: str,
    *,
    repo_root: Path | None = None,
    proof_file: Path | None = None,
    timeout_sec: int = 120,
    subdirs: tuple[str, ...] = ("omega_core", "tests"),
) -> dict[str, Any]:
    """Execute a verification command with a 64-bit random witness token and stamp repo state."""
    root = Path(repo_root) if repo_root else DEFAULT_REPO_ROOT
    pfile = Path(proof_file) if proof_file else DEFAULT_PROOF_FILE
    witness = secrets.token_hex(8)  # 64-bit random witness
    env = dict(os.environ)
    env["OMEGA_WITNESS_TOKEN"] = witness

    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
        rc = proc.returncode
        out_tail = (proc.stdout or "")[-800:]
        err_tail = (proc.stderr or "")[-800:]
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        rc = 124
        out_tail = (exc.stdout or "")[-800:] if isinstance(exc.stdout, str) else ""
        err_tail = f"timeout after {timeout_sec}s"
        timed_out = True
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)

    fp = compute_repo_fingerprint(root, subdirs=subdirs)
    out_hash = hashlib.sha256((out_tail + "\n" + err_tail + "\n" + witness).encode("utf-8", errors="ignore")).hexdigest()
    record = {
        "ok": rc == 0 and not timed_out,
        "command": command,
        "returncode": rc,
        "timed_out": timed_out,
        "elapsed_ms": elapsed_ms,
        "witness_token": witness,
        "witness_hash": out_hash,
        "recorded_at": round(time.time(), 3),
        "repo_fingerprint": fp["fingerprint"],
        "file_count": fp["file_count"],
        "repo_root": fp["repo_root"],
        "stdout_tail": out_tail[-300:],
        "stderr_tail": err_tail[-300:],
    }
    pfile.parent.mkdir(parents=True, exist_ok=True)
    pfile.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return record


def verify_measure_then_claim(
    *,
    repo_root: Path | None = None,
    proof_file: Path | None = None,
    max_age_sec: float = 3600.0,
    subdirs: tuple[str, ...] = ("omega_core", "tests"),
) -> dict[str, Any]:
    """Verify that the current repo state matches a passing witnessed proof (Measure-Then-Claim gate)."""
    root = Path(repo_root) if repo_root else DEFAULT_REPO_ROOT
    pfile = Path(proof_file) if proof_file else DEFAULT_PROOF_FILE
    if not pfile.exists():
        return {
            "ok": False,
            "reason": "missing_proof_record",
            "message": "No measured execution proof exists; run `omega v21 measure-record` before claiming DONE.",
        }
    try:
        rec = json.loads(pfile.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "reason": "corrupt_proof_record", "error": str(exc)}

    if not rec.get("ok") or rec.get("returncode") != 0:
        return {
            "ok": False,
            "reason": "last_proof_failed",
            "returncode": rec.get("returncode"),
            "command": rec.get("command"),
        }

    age = round(time.time() - float(rec.get("recorded_at", 0.0)), 1)
    if age > max_age_sec:
        return {
            "ok": False,
            "reason": "proof_expired",
            "age_sec": age,
            "max_age_sec": max_age_sec,
        }

    current_fp = compute_repo_fingerprint(root, subdirs=subdirs)
    if current_fp["fingerprint"] != rec.get("repo_fingerprint"):
        return {
            "ok": False,
            "reason": "stale_unmeasured_edits",
            "message": "Files changed after the last measured proof; re-run verification before claiming DONE.",
            "recorded_fingerprint": rec.get("repo_fingerprint", "")[:12],
            "current_fingerprint": current_fp["fingerprint"][:12],
        }

    return {
        "ok": True,
        "reason": "verified_fresh",
        "command": rec.get("command"),
        "witness_token": rec.get("witness_token"),
        "age_sec": age,
        "file_count": current_fp["file_count"],
        "fingerprint": current_fp["fingerprint"][:12],
    }


def audit_test_oracles(repo_root: Path | None = None) -> dict[str, Any]:
    """Oracle-Grading ('verify the verifier'): AST-scan tests/test_*.py for weak or fake tests."""
    root = Path(repo_root) if repo_root else DEFAULT_REPO_ROOT
    tests_dir = root / "tests"
    if not tests_dir.exists():
        return {"ok": False, "reason": "missing_tests_dir", "files_scanned": 0}

    test_files = sorted(tests_dir.glob("test_*.py"))
    zero_assertion_tests: list[str] = []
    tautology_asserts: list[str] = []
    swallowed_excepts: list[str] = []
    total_tests = 0

    for fp in test_files:
        src = fp.read_text(encoding="utf-8", errors="ignore")
        try:
            tree = ast.parse(src, filename=str(fp))
        except SyntaxError as exc:
            tautology_asserts.append(f"{fp.name}:SyntaxError:{exc.lineno}")
            continue

        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("test_"):
                continue
            total_tests += 1
            has_assert = False
            for sub in ast.walk(node):
                if isinstance(sub, ast.Assert):
                    has_assert = True
                    if isinstance(sub.test, ast.Constant) and sub.test.value is True:
                        tautology_asserts.append(f"{fp.name}:{node.name}:{sub.lineno} [assert True]")
                elif isinstance(sub, ast.Call):
                    attr = sub.func.attr if isinstance(sub.func, ast.Attribute) else (
                        sub.func.id if isinstance(sub.func, ast.Name) else ""
                    )
                    if attr.startswith(("assert", "_assert")) or attr in ("fail", "raises"):
                        has_assert = True
                        if attr == "assertTrue" and sub.args and isinstance(sub.args[0], ast.Constant) and sub.args[0].value is True:
                            tautology_asserts.append(f"{fp.name}:{node.name}:{sub.lineno} [assertTrue(True)]")
                        elif (
                            attr == "assertEqual"
                            and len(sub.args) >= 2
                            and isinstance(sub.args[0], (ast.Name, ast.Constant))
                            and ast.dump(sub.args[0]) == ast.dump(sub.args[1])
                        ):
                            tautology_asserts.append(f"{fp.name}:{node.name}:{sub.lineno} [assertEqual(x, x)]")
                elif (
                    isinstance(sub, ast.ExceptHandler)
                    and sub.type is None
                    and len(sub.body) == 1
                    and isinstance(sub.body[0], ast.Pass)
                ):
                    swallowed_excepts.append(f"{fp.name}:{node.name}:{sub.lineno} [bare except: pass]")
            if not has_assert:
                zero_assertion_tests.append(f"{fp.name}:{node.name}:{node.lineno}")

    ok = not (zero_assertion_tests or tautology_asserts or swallowed_excepts)
    return {
        "ok": ok,
        "files_scanned": len(test_files),
        "total_test_methods": total_tests,
        "zero_assertion_tests": zero_assertion_tests[:15],
        "tautology_asserts": tautology_asserts[:15],
        "swallowed_excepts": swallowed_excepts[:15],
    }


def hybrid_pbt_boundary_check(
    fn: Callable[[Any], Any],
    *,
    boundary_inputs: list[Any],
    random_generator: Callable[[random.Random], Any],
    invariant: Callable[[Any, Any], bool],
    metamorphic_pairs: list[tuple[Any, Any, Callable[[Any, Any], bool]]] | None = None,
    n_random: int = 50,
    seed: int = 42,
) -> dict[str, Any]:
    """Run Hybrid Property-Based + Boundary Example + Metamorphic Testing (pure stdlib, $0)."""
    rng = random.Random(seed)
    failures: list[dict[str, Any]] = []
    tested_boundary = 0
    tested_random = 0
    tested_metamorphic = 0

    for inp in boundary_inputs:
        tested_boundary += 1
        try:
            out = fn(inp)
            if not invariant(inp, out):
                failures.append({"phase": "boundary", "input": repr(inp)[:120], "output": repr(out)[:120], "error": "invariant_failed"})
        except Exception as exc:
            failures.append({"phase": "boundary", "input": repr(inp)[:120], "error": f"{type(exc).__name__}: {exc}"})

    for _ in range(max(0, n_random)):
        inp = random_generator(rng)
        tested_random += 1
        try:
            out = fn(inp)
            if not invariant(inp, out):
                failures.append({"phase": "pbt_random", "input": repr(inp)[:120], "output": repr(out)[:120], "error": "invariant_failed"})
        except Exception as exc:
            failures.append({"phase": "pbt_random", "input": repr(inp)[:120], "error": f"{type(exc).__name__}: {exc}"})

    for inp_a, inp_b, rel_check in (metamorphic_pairs or []):
        tested_metamorphic += 1
        try:
            out_a = fn(inp_a)
            out_b = fn(inp_b)
            if not rel_check(out_a, out_b):
                failures.append({
                    "phase": "metamorphic",
                    "input_a": repr(inp_a)[:80],
                    "input_b": repr(inp_b)[:80],
                    "error": "metamorphic_relation_violated",
                })
        except Exception as exc:
            failures.append({"phase": "metamorphic", "error": f"{type(exc).__name__}: {exc}"})

    return {
        "ok": len(failures) == 0,
        "tested_boundary": tested_boundary,
        "tested_random": tested_random,
        "tested_metamorphic": tested_metamorphic,
        "failure_count": len(failures),
        "failures": failures[:10],
    }


def run_builtin_pbt_self_check() -> dict[str, Any]:
    """Run hybrid PBT+Boundary+Metamorphic verification on OMEGA's own math/decision engines."""
    from omega_core import decision_engines as de

    results: dict[str, Any] = {}

    # 1. Extremizing aggregator: monotonicity, boundary [0, 1], symmetry
    results["extremize_forecasts"] = hybrid_pbt_boundary_check(
        lambda ps: de.extremize_forecasts(ps, alpha=1.73, overlap=0.0)["extremized"],
        boundary_inputs=[[0.0], [1.0], [0.5], [0.0, 1.0], [0.999999, 0.999999], [1e-9, 1e-9]],
        random_generator=lambda r: [r.random() for _ in range(r.randint(1, 7))],
        invariant=lambda _inp, out: isinstance(out, float) and math.isfinite(out) and 0.0 <= out <= 1.0,
        metamorphic_pairs=[
            ([0.6, 0.7], [0.7, 0.6], lambda a, b: abs(a - b) < 1e-9),  # permutation invariance
            ([0.7, 0.7], [0.3, 0.3], lambda a, b: abs((a + b) - 1.0) < 1e-9),  # complement symmetry
        ],
        n_random=60,
    )

    # 2. SPRT: finite stopping decision, monotonic in likelihood ratio
    results["sprt_evaluate"] = hybrid_pbt_boundary_check(
        lambda llrs: de.sprt_evaluate(llrs, alpha=0.05, beta=0.10),
        boundary_inputs=[[], [0.0], [10.0], [-10.0], [0.0, 0.0, 0.0]],
        random_generator=lambda r: [r.uniform(-3.0, 3.0) for _ in range(r.randint(1, 15))],
        invariant=lambda _inp, out: out["decision"] in ("reject_H0", "accept_H0", "continue") and math.isfinite(out["log_lr"]),
        metamorphic_pairs=[
            ([1.0, 0.5], [0.5, 1.0], lambda a, b: abs(a["log_lr"] - b["log_lr"]) < 1e-9),
        ],
        n_random=60,
    )

    # 3. Ergodicity / Ruin Check: detects absorbing ruin boundary cleanly
    results["ergodic_ruin_check"] = hybrid_pbt_boundary_check(
        lambda frac: de.ergodic_ruin_check(
            [{"prob": 0.5, "return_mult": 0.5}, {"prob": 0.5, "return_mult": -0.4}],
            stake_fraction=frac,
            current_capital=2500.0,
            ruin_floor=2000.0,
        ),
        boundary_inputs=[0.0, 0.01, 0.5, 1.0],
        random_generator=lambda r: r.uniform(0.0, 1.0),
        invariant=lambda _inp, out: math.isfinite(out["ensemble_ev_pct"]) and isinstance(out["ruin_breached"], bool),
        metamorphic_pairs=[
            (0.0, 0.99, lambda safe, risky: (not safe["ruin_breached"]) and risky["ruin_breached"]),
        ],
        n_random=50,
    )

    all_ok = all(v["ok"] for v in results.values())
    return {"ok": all_ok, "engines_verified": len(results), "results": results}


def run_live_consumer_smoke(*, include_network: bool = True) -> dict[str, Any]:
    """Unmocked Live Consumer Smoke Gate: runs actual live OMEGA CLI/subsystems end-to-end.

    Kills the 'Unit-Test-Only Illusion' reasoning defect by forcing real consumer execution.
    """
    import sys as _sys
    checks: dict[str, dict[str, Any]] = {}

    t0 = time.monotonic()
    try:
        from omega_core.corpus_store import query_local_corpus
        loc = query_local_corpus("LLM agent verification", top_k=3)
        hits = loc.get("top_hits") or []
        checks["corpus_fts5"] = {"ok": len(hits) > 0, "hits": len(hits), "ms": round((time.monotonic() - t0) * 1000, 1)}
    except Exception as exc:
        checks["corpus_fts5"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    t0 = time.monotonic()
    try:
        from omega_core.bug_sweep import run_bug_sweep
        bs = run_bug_sweep()
        checks["bug_sweep_and_oracles"] = {
            "ok": bool(bs.get("ok")),
            "files": bs.get("files_scanned", 0),
            "test_methods": bs.get("test_methods_audited", 0),
            "ms": round((time.monotonic() - t0) * 1000, 1),
        }
    except Exception as exc:
        checks["bug_sweep_and_oracles"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    t0 = time.monotonic()
    try:
        pbt = run_builtin_pbt_self_check()
        checks["pbt_self_check"] = {"ok": bool(pbt.get("ok")), "engines": pbt.get("engines_verified", 0), "ms": round((time.monotonic() - t0) * 1000, 1)}
    except Exception as exc:
        checks["pbt_self_check"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            [_sys.executable, "-m", "omega_core.cli", "doctor"],
            cwd=str(DEFAULT_REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=20,
        )
        doc = json.loads(proc.stdout) if proc.returncode == 0 and proc.stdout.strip() else {}
        checks["live_omega_doctor"] = {
            "ok": bool(doc.get("ok")),
            "health_score": doc.get("health_score"),
            "ms": round((time.monotonic() - t0) * 1000, 1),
        }
    except Exception as exc:
        checks["live_omega_doctor"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    if include_network:
        t0 = time.monotonic()
        try:
            from omega_core.auto_intent import run_auto_intent
            ai = run_auto_intent("armwrestling tendon stiffness 2026", live_network=True)
            checks["live_auto_intent"] = {
                "ok": bool(ai.get("ok")),
                "intent": ai.get("intent"),
                "primary_count": (ai.get("data") or {}).get("primary_count", 0),
                "ms": round((time.monotonic() - t0) * 1000, 1),
            }
        except Exception as exc:
            checks["live_auto_intent"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        t0 = time.monotonic()
        try:
            from omega_core.omni_fetch import fetch_any
            fr = fetch_any("https://arxiv.org/abs/2611.10063")
            checks["live_omni_fetch"] = {
                "ok": bool(fr.get("ok")) and len(fr.get("text") or "") > 500,
                "chars": len(fr.get("text") or ""),
                "ms": round((time.monotonic() - t0) * 1000, 1),
            }
        except Exception as exc:
            checks["live_omni_fetch"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    failed = [k for k, v in checks.items() if not v.get("ok")]
    return {
        "ok": len(failed) == 0,
        "checks_passed": len(checks) - len(failed),
        "checks_total": len(checks),
        "failed_checks": failed,
        "checks": checks,
    }
