"""Mechanical Planner -> Coder Pool -> Test -> Failure Review -> Rebuild loop.

A failed verification is never retried blindly: the failing output is parsed
deterministically (test names, ``File "...", line N`` locations, exception
types, syntax/import errors, timeouts), scope and invariant violations are
checked, and a structured *perfected_spec* is synthesized (or enriched by an
injected ``reviewer_fn``) for the next coder. Rounds alternate across the
coder pool, and an ambiguous verify timeout (rc=124) is re-verified once with
a doubled budget before any rebuild is issued (Mansoor 2026 rule, same as
``omega_core.free_compute.code_and_verify``).

Every ``subprocess.run`` call in this module carries an explicit ``timeout=``
so ``omega v21 bug-sweep`` stays at 0 findings.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "BuildPlan",
    "DEFAULT_CODERS",
    "FAILOVER_CODER_POOL",
    "diagnose_failure",
    "execute_plan_build_loop",
    "main",
]

DEFAULT_CODERS: tuple[str, ...] = (
    "opencode/muse-ember-1.1-free",
    "opencode/deepseek-v4.1-flash-free",
)
FAILOVER_CODER_POOL: tuple[str, ...] = (
    "opencode/deepseek-v4.1-flash-free",
    "opencode/mimo-v2.6-flash-free",
    "opencode/muse-ember-1.1-free",
    "opencode/subq-savant-1.4-free",
)

_FILE_LINE_RE = re.compile(r'File "([^"]+)", line (\d+)')
_PY_LINE_RE = re.compile(r"([\w./-]+\.py):(\d+)")
_EXCEPTION_RE = re.compile(r"\b([A-Za-z_][\w.]*(?:Error|Exception))\b")
_FAIL_TEST_RES = (
    re.compile(r"^(?:FAIL|ERROR):\s+([A-Za-z_][\w.]*(?:\s*\([^)]*\))?)", re.M),
    re.compile(r"^FAILED\s+(\S+)", re.M),
    re.compile(r"^([A-Za-z_][\w.:/-]*test\w*)\s+(?:\.{3}\s*)?(?:FAILED|FAIL|ERROR)\b", re.M),
    re.compile(r"_{2,}\s*([A-Za-z_][\w.]*)\s*_{2,}"),
)
_NEG_PREFIXES = ("must_not:", "must-not:", "forbidden:", "no:", "!")


@dataclass
class BuildPlan:
    """One mechanical build job: goal + spec, target files, verify gate."""

    goal: str
    target_files: list[str]
    spec: str
    verify_cmd: str
    invariants: list[str] = field(default_factory=list)
    coders: tuple[str, ...] = DEFAULT_CODERS

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "target_files": list(self.target_files),
            "spec": self.spec,
            "verify_cmd": self.verify_cmd,
            "invariants": list(self.invariants),
            "coders": list(self.coders),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BuildPlan:
        coders = tuple(str(c) for c in (data.get("coders") or DEFAULT_CODERS))
        return cls(
            goal=str(data.get("goal", "")),
            target_files=[str(f) for f in (data.get("target_files") or [])],
            spec=str(data.get("spec", "")),
            verify_cmd=str(data.get("verify_cmd", "")),
            invariants=[str(i) for i in (data.get("invariants") or [])],
            coders=coders or DEFAULT_CODERS,
        )


def _norm_path(p: str) -> str:
    s = str(p).strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


def _in_scope(changed: str, targets: list[str]) -> bool:
    c = _norm_path(changed)
    for t in targets:
        tn = _norm_path(t)
        if c == tn or c.endswith("/" + tn) or tn.endswith("/" + c):
            return True
    return False


def _parse_failure(output: str, verify_rc: int) -> tuple[str, list[str], list[str], list[str]]:
    """Return (failure_kind, failing_locations, failing_tests, exceptions)."""
    locations: list[str] = []
    for path, line in _FILE_LINE_RE.findall(output):
        loc = f"{path}:{line}"
        if loc not in locations:
            locations.append(loc)
    for path, line in _PY_LINE_RE.findall(output):
        loc = f"{path}:{line}"
        if loc not in locations:
            locations.append(loc)

    tests: list[str] = []
    for rx in _FAIL_TEST_RES:
        for name in rx.findall(output):
            name = name.strip()
            if name and name not in tests:
                tests.append(name)

    exceptions: list[str] = []
    for name in _EXCEPTION_RE.findall(output):
        if name not in exceptions:
            exceptions.append(name)

    low = output.lower()
    if verify_rc == 124:
        kind = "timeout"
    elif "SyntaxError" in exceptions or "IndentationError" in exceptions or "syntaxerror" in low:
        kind = "syntax_error"
    elif "ImportError" in exceptions or "ModuleNotFoundError" in exceptions:
        kind = "import_error"
    elif "AssertionError" in exceptions or "assertionerror" in low:
        kind = "assertion_error"
    elif tests or "FAILED" in output:
        kind = "test_failure"
    elif verify_rc != 0:
        kind = "verify_failure"
    else:
        kind = "unknown"
    return kind, locations, tests, exceptions


def _invariant_violations(invariants: list[str], git_diff: str, verify_output: str) -> list[str]:
    """Invariants are required substrings (negated with ``must_not:``/``!``).

    A positive invariant is violated when the combined diff+output is
    non-empty and does not contain it; a negated invariant is violated when
    its needle is present. Empty evidence proves nothing, so nothing is
    flagged (invariants are still carried into the perfected spec).
    """
    combined = "\n".join(p for p in (git_diff or "", verify_output or "") if p)
    violated: list[str] = []
    for inv in invariants or []:
        if not inv:
            continue
        neg = next((p for p in _NEG_PREFIXES if inv.startswith(p)), "")
        if neg:
            needle = inv[len(neg):].strip()
            if needle and needle in combined:
                violated.append(inv)
        elif combined.strip() and inv not in combined:
            violated.append(inv)
    return violated


def _synth_perfected_spec(
    plan: BuildPlan,
    *,
    round_idx: int,
    coder_model: str,
    verify_rc: int,
    failure_kind: str,
    failing_locations: list[str],
    failing_tests: list[str],
    exceptions: list[str],
    out_of_scope: list[str],
    invariant_violations: list[str],
    root_cause: str,
    verify_output: str,
) -> str:
    targets = ", ".join(plan.target_files) if plan.target_files else "(none declared)"
    inv_text = ", ".join(plan.invariants) if plan.invariants else "(none)"
    oos_text = ", ".join(out_of_scope) if out_of_scope else "none"
    viol_text = ", ".join(invariant_violations) if invariant_violations else "none detected"
    loc_text = ", ".join(failing_locations) if failing_locations else "none parsed"
    test_text = ", ".join(failing_tests) if failing_tests else "none parsed"
    exc_text = ", ".join(exceptions) if exceptions else "none parsed"
    return "\n".join([
        f"PERFECTED SPEC (rebuild round {round_idx + 1}, after coder {coder_model} failed round {round_idx})",
        "(a) Original Goal & Spec:",
        f"Goal: {plan.goal}",
        f"Spec:\n{plan.spec}",
        f"Target files (only these may be edited): {targets}",
        f"Invariants: {inv_text}",
        "(b) Exact Root Cause & Failing Assertions:",
        f"failure_kind={failure_kind} verify_rc={verify_rc}",
        f"root_cause: {root_cause}",
        f"failing_locations: {loc_text}",
        f"failing_tests: {test_text}",
        f"exceptions: {exc_text}",
        f"verify_output (tail):\n{verify_output[-1600:]}",
        "(c) Scope/Invariant Corrections:",
        f"out_of_scope_files (revert / do not touch): {oos_text}",
        f"invariant_violations: {viol_text}",
        "Edit ONLY the target files above; restore any out-of-scope file; satisfy every invariant verbatim.",
        "(d) Surgical Rebuild Instructions:",
        "- Fix exactly the failing locations/assertions above with the smallest correct change.",
        "- Do not refactor unrelated code, do not rename public APIs, do not touch out-of-scope files.",
        "- Re-run the exact verify command below and iterate until it exits 0.",
        "(e) Exact verify_cmd that must exit 0:",
        plan.verify_cmd,
    ])


def diagnose_failure(
    plan: BuildPlan,
    round_idx: int,
    coder_model: str,
    verify_rc: int,
    verify_output: str,
    changed_files: list[str] | None = None,
    git_diff: str = "",
    reviewer_fn=None,
) -> dict[str, Any]:
    """Parse a failed verify deterministically and synthesize the rebuild spec.

    Returns exactly: round, coder_model, verify_rc, failure_kind,
    failing_locations, out_of_scope_files, root_cause, perfected_spec.
    When ``reviewer_fn`` is callable it is called with this diagnosis dict
    (same object, so in-place enrichment works); a returned dict may override
    ``root_cause``/``perfected_spec``, a returned string becomes the
    ``perfected_spec``, and ``None`` keeps the synthesized spec.
    """
    out = str(verify_output or "")
    kind, locations, tests, exceptions = _parse_failure(out, int(verify_rc))

    changed = [str(f) for f in (changed_files or [])]
    out_of_scope: list[str] = []
    if plan.target_files:
        for f in changed:
            if f and not _in_scope(f, list(plan.target_files)):
                out_of_scope.append(f)

    violations = _invariant_violations(list(plan.invariants or []), git_diff or "", out)

    bits = [f"{kind} (rc={verify_rc}) by {coder_model} in round {round_idx}"]
    if exceptions:
        bits.append("exceptions=" + ",".join(exceptions))
    if tests:
        bits.append("failing_tests=" + ",".join(tests))
    if locations:
        bits.append("locations=" + ",".join(locations))
    if out_of_scope:
        bits.append("out_of_scope_files=" + ",".join(out_of_scope))
    if violations:
        bits.append("invariant_violations=" + ",".join(violations))
    if not (exceptions or tests or locations):
        tail_lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        if tail_lines:
            bits.append("last_output: " + tail_lines[-1][:240])
    root_cause = "; ".join(bits)[:900]

    diagnosis: dict[str, Any] = {
        "round": round_idx,
        "coder_model": coder_model,
        "verify_rc": int(verify_rc),
        "failure_kind": kind,
        "failing_locations": locations,
        "out_of_scope_files": out_of_scope,
        "root_cause": root_cause,
        "perfected_spec": _synth_perfected_spec(
            plan,
            round_idx=round_idx,
            coder_model=coder_model,
            verify_rc=int(verify_rc),
            failure_kind=kind,
            failing_locations=locations,
            failing_tests=tests,
            exceptions=exceptions,
            out_of_scope=out_of_scope,
            invariant_violations=violations,
            root_cause=root_cause,
            verify_output=out,
        ),
    }

    if callable(reviewer_fn):
        try:
            enriched = reviewer_fn(diagnosis)
        except Exception as exc:  # reviewer must never break the loop
            diagnosis["root_cause"] = f"{diagnosis['root_cause']}; reviewer_failed={type(exc).__name__}: {exc}"
            return diagnosis
        if isinstance(enriched, dict):
            if enriched.get("root_cause"):
                diagnosis["root_cause"] = str(enriched["root_cause"])
            if enriched.get("perfected_spec"):
                diagnosis["perfected_spec"] = str(enriched["perfected_spec"])
        elif isinstance(enriched, str) and enriched.strip():
            diagnosis["perfected_spec"] = enriched
    return diagnosis


def _default_verify(cmd: str, timeout_s: int, cwd: str | None) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["bash", "-c", str(cmd)], capture_output=True, text=True,
            timeout=int(timeout_s), cwd=cwd,
        )
        rc = int(proc.returncode)
        parts = [p for p in (proc.stdout or "", proc.stderr or "") if p]
    except subprocess.TimeoutExpired as exc:
        rc = 124
        parts = []
        for chunk in (getattr(exc, "stdout", ""), getattr(exc, "stderr", "")):
            if chunk:
                parts.append(chunk.decode("utf-8", "ignore") if isinstance(chunk, bytes) else str(chunk))
        if not parts:
            parts.append(f"verify timed out after {timeout_s}s")
    except FileNotFoundError:
        return 127, "bash binary not found"
    except Exception as exc:
        return 1, f"{type(exc).__name__}: {exc}"
    return rc, "\n".join(parts)


def _coerce_verify(result: Any) -> tuple[int, str]:
    if isinstance(result, tuple) and len(result) == 2:
        return int(result[0]), str(result[1] or "")
    if isinstance(result, list) and len(result) == 2:
        return int(result[0]), str(result[1] or "")
    if isinstance(result, dict):
        rc = result.get("verify_rc", result.get("rc", result.get("returncode", 1)))
        out = result.get("verify_output", result.get("output", result.get("stdout", "")))
        return int(rc), str(out or "")
    if isinstance(result, int):
        return result, ""
    return 1, str(result or "")


def _git_changes(cwd: str | None) -> tuple[list[str], str]:
    """Best-effort (changed_files, git_diff); []/'' outside a git repo."""
    try:
        rev = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            capture_output=True, text=True, timeout=15, cwd=cwd,
        )
    except (OSError, subprocess.SubprocessError):
        return [], ""
    if int(rev.returncode) != 0:
        return [], ""

    changed: list[str] = []
    try:
        st = subprocess.run(
            ["git", "status", "--porcelain"], capture_output=True, text=True, timeout=15, cwd=cwd,
        )
        for line in (st.stdout or "").splitlines():
            path = line[3:].strip() if len(line) > 3 else line.strip()
            if " -> " in path:
                path = path.rsplit(" -> ", 1)[-1].strip()
            path = path.strip('"')
            if path and path not in changed:
                changed.append(path)
    except (OSError, subprocess.SubprocessError):
        pass

    diff = ""
    try:
        gd = subprocess.run(
            ["git", "diff", "HEAD"], capture_output=True, text=True, timeout=15, cwd=cwd,
        )
        diff = (gd.stdout or "")[:8000]
    except (OSError, subprocess.SubprocessError):
        diff = ""
    return changed, diff


def _file_hashes(plan: BuildPlan, cwd: str | None) -> dict[str, str]:
    base = Path(cwd) if cwd else Path.cwd()
    hashes: dict[str, str] = {}
    for tf in plan.target_files or []:
        p = Path(tf)
        if not p.is_absolute():
            p = base / p
        if p.is_file():
            hashes[str(tf)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return hashes


def _trajectory_diff(failed: dict[str, Any], fixed: dict[str, Any]) -> dict[str, Any]:
    """Summarize exact fixed files + rc transition between two round snapshots."""
    before = dict(failed.get("file_hashes") or {})
    after = dict(fixed.get("file_hashes") or {})
    changed = sorted(f for f in set(before) | set(after) if before.get(f) != after.get(f))
    return {
        "from_round": int(failed.get("round") or 1),
        "to_round": int(fixed.get("round") or 1),
        "rc_transition": f"{int(failed.get('verify_rc', 1))}->{int(fixed.get('verify_rc', 0))}",
        "fixed_files": changed,
        "changed_files": changed,
        "hash_deltas": {f: {"from": before.get(f, ""), "to": after.get(f, "")} for f in changed},
        "summary": (
            f"round {failed.get('round')} rc={failed.get('verify_rc')} -> "
            f"round {fixed.get('round')} rc={fixed.get('verify_rc')}; "
            f"fixed files: {', '.join(changed) if changed else '(none)'}"
        ),
    }


_EXO_CACHE: dict[str, Any] = {}


def _load_exocortex_sibling(name: str):
    """Load exocortex/<name>.py by path (cached); None when unavailable."""
    if name in _EXO_CACHE:
        return _EXO_CACHE[name]
    module = None
    try:
        import importlib.util

        here = Path(__file__).resolve()
        sibling = here.parent.parent / "exocortex" / f"{name}.py"
        if sibling.is_file():
            mod_name = f"_planbuild_exo_{name}"
            spec = importlib.util.spec_from_file_location(mod_name, sibling)
            if spec is not None and spec.loader is not None:
                module = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = module
                spec.loader.exec_module(module)
    except Exception as _exc:  # persistence must never break a build
        _ = _exc
        module = None
    _EXO_CACHE[name] = module
    return module


def _is_temp_dir(cwd: str | None) -> bool:
    """True when cwd is a throwaway test dir (unit tests must stay hermetic)."""
    if not cwd:
        return False
    try:
        resolved = Path(cwd).expanduser().resolve()
    except (OSError, RuntimeError):
        return False
    bases: list[Path] = []
    for raw in (tempfile.gettempdir(), os.environ.get("TMPDIR", "")):
        if raw:
            try:
                bases.append(Path(raw).expanduser().resolve())
            except (OSError, RuntimeError):
                continue
    for base in bases:
        if resolved == base or base in resolved.parents:
            return True
    parts = {p.lower() for p in resolved.parts}
    if "tmp" in parts or "temp" in parts:
        return True
    return any(
        p.startswith(("omega_build_selftest", "omega_iso_", "oc_persist", "tmp"))
        for p in parts
    )


def _persist_build_trajectory(
    plan: BuildPlan,
    result: dict[str, Any],
    *,
    cwd: str | None = None,
    force: bool = False,
) -> str | None:
    """Persist a finished build trajectory + one observational-memory line.

    Writes ``<singularity_root>/sandboxes/trajectories/build_<run_id>.json``
    (via ``artifact_sandbox.trajectory_dir()``) and calls
    ``observational_memory.observe(...)`` with a single concise summary.
    Hermetic by default: skipped when ``OMEGA_PERSIST_BUILD_RECORDS=0`` or
    when ``cwd`` is a temp test dir, unless ``force=True`` (explicit
    ``persist_trajectory=True``). Returns the trajectory path or None.
    """
    if os.environ.get("OMEGA_PERSIST_BUILD_RECORDS", "1") == "0":
        return None
    if not force and _is_temp_dir(cwd):
        return None
    try:
        from omega_core.errors import swallow as _swallow
    except Exception as _imp_exc:  # standalone script mode fallback
        _swallow = lambda *_a, **_k: None  # noqa: E731
        _ = _imp_exc
    traj_path: str | None = None
    try:
        sandbox_mod = _load_exocortex_sibling("artifact_sandbox")
        if sandbox_mod is None:
            return None
        stamp = f"{int(time.time() * 1000)}-{hashlib.sha256(f'{plan.goal}|{plan.verify_cmd}|{time.time()}'.encode()).hexdigest()[:8]}"
        run_id = f"build_{stamp}"
        if hasattr(sandbox_mod, "trajectory_path"):
            traj_path = str(sandbox_mod.trajectory_path(run_id))
        else:
            traj_path = str(Path(sandbox_mod.trajectory_dir()) / f"{run_id}.json")
        Path(traj_path).parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "run_id": run_id,
            "goal": plan.goal,
            "target_files": list(plan.target_files or []),
            "spec": plan.spec,
            "verify_cmd": plan.verify_cmd,
            "invariants": list(plan.invariants or []),
            "cwd": str(cwd or ""),
            "ts": time.time(),
            "result": result,
        }
        tmp = Path(traj_path).with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        tmp.replace(traj_path)
    except Exception as _exc:  # persistence must never break a build
        _swallow("plan_build_persist_trajectory", _exc)
        traj_path = None
    try:
        om_mod = _load_exocortex_sibling("observational_memory")
        if om_mod is not None and hasattr(om_mod, "observe"):
            emoji = "🟡" if result.get("ok") else "🔴"
            summary = (
                f"{emoji} omega build {result.get('status')} rounds={result.get('rounds')} "
                f"verify_rc={result.get('verify_rc')} goal={str(plan.goal)[:120]}"
            )
            om_mod.observe([summary])
    except Exception as _exc:  # persistence must never break a build
        _swallow("plan_build_persist_observe", _exc)
    return traj_path


def _normalize_critic_report(raw: Any) -> dict[str, Any]:
    """Coerce any critic return shape into {model, ok, verdict, summary}."""
    report: dict[str, Any] = raw if isinstance(raw, dict) else {}
    verdict = str(report.get("verdict") or "").strip().upper()
    if verdict not in ("PASS", "FAIL"):
        verdict = "PASS" if report.get("ok") else "FAIL"
    ok = bool(report.get("ok")) if "ok" in report else verdict == "PASS"
    if verdict == "PASS":
        ok = bool(ok and verdict == "PASS")
    summary = str(report.get("summary") or report.get("text") or report.get("critique") or "")
    return {
        "model": str(report.get("model") or report.get("model_used") or "injected-critic"),
        "ok": ok,
        "verdict": verdict,
        "summary": summary[:1000],
    }


def _default_critic(plan: BuildPlan, result: dict[str, Any], timeout_s: int = 120) -> dict[str, Any]:
    """Hostile clean-slate DeepSeek-1214 red-team review of a verified build.

    The critic sees only the plan + claimed result (never the coder's
    reasoning) and is instructed to hunt for unwired real-home surfaces,
    skipped edge cases, and unverified claims. First PASS/FAIL token in the
    reply is the verdict. Never mutates files.
    """
    from omega_core.free_compute import DEEPSEEK_V41_1214, run_deepseek_1214

    prompt = (
        "You are a hostile clean-slate red-team reviewer. You have no prior "
        "context and you must not trust the coder. Reply with exactly one "
        "verdict as the FIRST word: PASS or FAIL, then a short summary.\n"
        "FAIL the build if any of these hold: (1) claimed files/symbols are "
        "not actually wired into real-home production paths (check exact "
        "file paths and function names in the claim), (2) an edge case or "
        "error path is skipped (empty input, timeout, None stub, stale "
        "state), (3) any claim is unverified (no test/command evidence), "
        "(4) scope or invariant violations. PASS only with concrete "
        "evidence the verify gate really exercised the changed code.\n\n"
        f"GOAL: {plan.goal}\n"
        f"SPEC: {plan.spec}\n"
        f"TARGET FILES (only these may be edited): {', '.join(plan.target_files)}\n"
        f"INVARIANTS: {', '.join(plan.invariants) or '(none)'}\n"
        f"VERIFY CMD: {plan.verify_cmd}\n"
        f"RESULT: status={result.get('status')} rounds={result.get('rounds')} "
        f"coder={result.get('coder_used')} hashes={result.get('file_hashes')}\n"
        f"VERIFY OUTPUT (tail): {str(result.get('verify_output') or '')[-1200:]}\n"
    )
    res = run_deepseek_1214(prompt, timeout_s=int(timeout_s))
    text = str(res.get("text") or res.get("stdout") or res.get("stderr") or "")
    model_used = str(res.get("model_used") or DEEPSEEK_V41_1214)
    fallback_from = ""
    if not res.get("ok") or _has_rate_limit_text(text):
        try:
            from omega_core.critic import call_gemini_rest

            g_res = call_gemini_rest(prompt, timeout_s=min(int(timeout_s), 30))
            if isinstance(g_res, dict) and g_res.get("ok") and str(g_res.get("text") or "").strip():
                fallback_from = model_used
                res = g_res
                text = str(g_res.get("text") or "")
                model_used = str(g_res.get("model") or "gemini-rest-critic")
        except Exception as _exc:
            from .errors import swallow

            swallow("plan_build_loop.gemini_critic_fallback", _exc, hot=True)
    m = re.search(r"\b(PASS|FAIL)\b", text)
    verdict = m.group(1) if m else "FAIL"
    out = {
        "model": model_used,
        "ok": bool(res.get("ok")) and verdict == "PASS",
        "verdict": verdict,
        "summary": text.strip()[:1000],
    }
    if fallback_from:
        out["fallback_from"] = fallback_from
    return out


_CODER_RATE_LIMIT_RE = re.compile(
    r"(?:free\s+usage\s+limit\s+reached|connect\s+a\s+provider\s+or\s+subscribe|"
    r"subscribe\s+to\s+opencode|rate[\s_-]*limit(?:ed|ing)?|too\s+many\s+requests|"
    r"quota[\s_-]*exceeded|usage\s+limit\s+(?:reached|exceeded)|"
    r"(?:http|status|code|error|returned)[^\n]{0,36}\b429\b|\b429\b[^\n]{0,36}(?:too\s+many|rate|limit|quota|error))",
    re.IGNORECASE,
)


def _has_rate_limit_text(*texts: Any) -> bool:
    try:
        from omega_core.free_compute import is_rate_limit_error

        if is_rate_limit_error(*texts):
            return True
    except (ImportError, AttributeError, TypeError) as _exc:
        from .errors import swallow

        swallow("plan_build_loop.rate_limit_import", _exc, hot=True)
    return any(bool(raw and _CODER_RATE_LIMIT_RE.search(str(raw))) for raw in texts)


def _parse_coder_result(res: Any) -> dict[str, Any]:
    """Normalize coder_fn return shape into {ok, rc, rate_limited, error}."""
    if res is None:
        return {"ok": True, "rc": 0, "rate_limited": False, "error": ""}
    if isinstance(res, bool):
        return {"ok": res, "rc": 0 if res else 1, "rate_limited": False, "error": "" if res else "coder_returned_false"}
    if isinstance(res, int):
        return {"ok": res == 0, "rc": int(res), "rate_limited": False, "error": "" if res == 0 else f"coder_rc={res}"}
    if isinstance(res, str):
        rl = _has_rate_limit_text(res)
        return {"ok": not rl, "rc": 1 if rl else 0, "rate_limited": rl, "error": "rate_limit" if rl else ""}
    if isinstance(res, dict):
        ok_raw = res.get("ok")
        rc_raw = res.get("rc", res.get("returncode"))
        try:
            rc = (0 if ok_raw is not False else 1) if rc_raw is None else int(rc_raw)
        except (TypeError, ValueError):
            rc = 1
        texts = [res.get("stdout"), res.get("stderr"), res.get("text"), res.get("error"), res.get("message")]
        rl = bool(res.get("rate_limited")) or _has_rate_limit_text(*texts)
        payload_err = False
        txt_s = str(res.get("text") or "").strip()
        if txt_s.startswith("{"):
            try:
                parsed = json.loads(txt_s)
                if isinstance(parsed, dict) and "error" in parsed and len(parsed) <= 3:
                    payload_err = True
            except ValueError:
                pass
        has_err = bool(res.get("error")) or payload_err
        coder_ok = (ok_raw is not False) and (rc == 0) and (not rl) and (not has_err)
        eff_rc = rc if rc != 0 else (0 if coder_ok else 1)
        err_msg = str(res.get("error") or ("rate_limit" if rl else "") or res.get("stderr") or "")[:300]
        return {"ok": coder_ok, "rc": eff_rc, "rate_limited": rl, "error": err_msg}
    return {"ok": True, "rc": 0, "rate_limited": False, "error": ""}


def execute_plan_build_loop(
    plan: BuildPlan,
    *,
    cwd: str | None = None,
    max_rounds: int = 3,
    coder_fn=None,
    verify_fn=None,
    reviewer_fn=None,
    timeout_s: int = 180,
    verify_timeout_s: int = 90,
    persist_trajectory: bool | None = None,
    critic: bool = False,
    critic_fn=None,
    critic_timeout_s: int = 120,
    backoff_fn=None,
) -> dict[str, Any]:
    """Run coder rounds (alternating the pool) until verify exits 0.

    ``coder_fn(spec, model)`` and ``verify_fn(verify_cmd, timeout_s)`` are
    injectable for offline tests. Defaults: coder via
    ``omega_core.free_compute.run_free(..., role='code', fallback=False)`` and
    verify via ``bash -c`` with an explicit subprocess timeout.
    """
    if coder_fn is None:
        from omega_core.free_compute import run_free

        def coder_fn(prompt: str, model: str) -> Any:  # type: ignore[no-redef]
            enriched = (
                f"{prompt}\n\nGoal: {plan.goal}\n"
                f"Target files (only these may be edited): {', '.join(plan.target_files)}\n"
                f"Invariants: {', '.join(plan.invariants) or '(none)'}\n"
                f"Verify command (must exit 0): {plan.verify_cmd}"
            )
            return run_free(enriched, role="code", model=model, cwd=cwd, timeout=timeout_s, fallback=False)

    if verify_fn is None:
        def verify_fn(cmd: str, timeout: int) -> tuple[int, str]:  # type: ignore[no-redef]
            return _default_verify(cmd, int(timeout), cwd)

    coders = tuple(plan.coders) or DEFAULT_CODERS
    rounds_total = max(1, int(max_rounds))
    history: list[dict[str, Any]] = []
    snapshots: list[dict[str, Any]] = []
    last_diag: dict[str, Any] | None = None
    last_rc = 1
    last_coder = coders[-1]
    cur_spec = plan.spec
    unhealthy_coders: set[str] = set()
    rounds_run = 0

    for round_idx in range(1, rounds_total + 1):
        rounds_run = round_idx
        primary = coders[(round_idx - 1) % len(coders)]
        round_candidates: list[str] = []
        for cand in (primary, *coders, *FAILOVER_CODER_POOL):
            if cand not in unhealthy_coders and cand not in round_candidates:
                round_candidates.append(cand)
        if not round_candidates:
            round_candidates = [primary]

        _round_t0 = time.perf_counter()
        coder = round_candidates[0]
        coder_attempts: list[dict[str, Any]] = []
        coders_failed: list[str] = []
        hashes_changed = False
        ran_verify = False
        verify_rc = 1
        verify_out = ""
        post_hashes = _file_hashes(plan, cwd)

        for cand_idx, cand_coder in enumerate(round_candidates):
            coder = cand_coder
            last_coder = cand_coder
            pre_hashes = _file_hashes(plan, cwd)
            coder_exc = ""
            try:
                raw_coder_res = coder_fn(cur_spec, cand_coder)
                parsed_coder = _parse_coder_result(raw_coder_res)
            except Exception as exc:
                coder_exc = f"{type(exc).__name__}: {exc} (coder raised)"
                parsed_coder = {"ok": False, "rc": 1, "rate_limited": False, "error": coder_exc}

            post_hashes = _file_hashes(plan, cwd)
            hashes_changed = post_hashes != pre_hashes
            coder_attempts.append({
                "coder_model": cand_coder,
                "coder_ok": bool(parsed_coder["ok"]),
                "coder_rc": int(parsed_coder["rc"]),
                "rate_limited": bool(parsed_coder["rate_limited"]),
                "hashes_changed": hashes_changed,
            })

            if (not parsed_coder["ok"]) and (not hashes_changed):
                unhealthy_coders.add(cand_coder)
                coders_failed.append(cand_coder)
                verify_rc = int(parsed_coder["rc"]) or 1
                verify_out = (
                    coder_exc
                    or f"coder_zero_edit_failure: {cand_coder} failed ({parsed_coder['error'] or 'rc=' + str(verify_rc)}) with unchanged file hashes"
                )
                if cand_idx + 1 < len(round_candidates):
                    if callable(backoff_fn):
                        backoff_fn(len(coders_failed), cand_coder)
                    else:
                        time.sleep(min(0.05 * len(coders_failed), 0.25))
                    continue
                break

            verify_rc, verify_out = _coerce_verify(verify_fn(plan.verify_cmd, verify_timeout_s))
            if verify_rc == 124:
                # Ambiguous timeout: the write may have landed. Re-verify
                # once with a doubled budget before any rebuild (Mansoor 2026).
                verify_rc, verify_out = _coerce_verify(
                    verify_fn(plan.verify_cmd, verify_timeout_s * 2)
                )
            ran_verify = True
            post_hashes = _file_hashes(plan, cwd)
            break

        last_rc = int(verify_rc)
        snapshot = {
            "round": round_idx,
            "coder_model": coder,
            "verify_rc": int(verify_rc),
            "file_hashes": post_hashes,
            "hashes_changed": hashes_changed,
            "coder_attempts": coder_attempts,
            "coders_failed": coders_failed,
            "duration_ms": int(round((time.perf_counter() - _round_t0) * 1000)),
        }
        snapshots.append(snapshot)

        if ran_verify and verify_rc == 0:
            success: dict[str, Any] = {
                "ok": True,
                "status": "DONE",
                "rounds": round_idx,
                "coder_used": coder,
                "verify_rc": 0,
                "verify_output": str(verify_out)[-2000:],
                "history": history,
                "file_hashes": snapshot["file_hashes"],
                "trajectory_snapshots": snapshots,
                "round_snapshots": snapshots,
            }
            if round_idx >= 2 and history:
                success["trajectory_diff"] = _trajectory_diff(snapshots[0], snapshot)
            if critic:
                # Hostile clean-slate gate (Layer 5): only after verify_rc==0.
                # Default off, so offline tests are never broken by the critic.
                try:
                    _fn = critic_fn or (lambda p, r: _default_critic(p, r, critic_timeout_s))
                    _report = _normalize_critic_report(_fn(plan, success))
                except Exception as _exc:
                    try:
                        from omega_core.errors import swallow as _swallow_critic
                    except Exception as _imp_exc:
                        _swallow_critic = lambda *_a, **_k: None  # noqa: E731
                        _ = _imp_exc
                    _swallow_critic("plan_build_critic", _exc, hot=True)
                    _report = {
                        "model": "critic-error",
                        "ok": False,
                        "verdict": "FAIL",
                        "summary": f"{type(_exc).__name__}: {_exc}"[:1000],
                    }
                success["critic_report"] = _report
                if _report.get("verdict") == "FAIL" or not _report.get("ok"):
                    success["ok"] = False
                    success["status"] = "NEEDS_ARCHITECT_REVIEW"
                    success["critic_failed"] = True
            _traj = _persist_build_trajectory(
                plan, success, cwd=cwd, force=bool(persist_trajectory)
            )
            if _traj:
                success["trajectory_path"] = _traj
            return success

        changed_files, git_diff = _git_changes(cwd)
        diag = diagnose_failure(
            plan, round_idx, coder, int(verify_rc), str(verify_out),
            changed_files=changed_files, git_diff=git_diff, reviewer_fn=reviewer_fn,
        )
        history.append(diag)
        last_diag = diag
        cur_spec = str(diag["perfected_spec"])

        if not ran_verify and set(coders).union(FAILOVER_CODER_POOL).issubset(unhealthy_coders):
            break

    failure: dict[str, Any] = {
        "ok": False,
        "status": "NEEDS_ARCHITECT_REVIEW",
        "rounds": rounds_run,
        "coder_used": last_coder,
        "verify_rc": last_rc,
        "last_diagnosis": last_diag,
        "history": history,
        "trajectory_snapshots": snapshots,
        "round_snapshots": snapshots,
    }
    _traj = _persist_build_trajectory(plan, failure, cwd=cwd, force=bool(persist_trajectory))
    if _traj:
        failure["trajectory_path"] = _traj
    return failure


def _run_selftest() -> int:
    """In-memory 2-round fail-then-fix self-test; prints JSON, returns 0/1."""
    coders_tried: list[str] = []
    with tempfile.TemporaryDirectory(prefix="omega_build_selftest_") as td:
        base = Path(td)
        plan = BuildPlan(
            goal="selftest: write demo.py with VALUE = 42",
            target_files=["demo.py"],
            spec="Create demo.py containing exactly VALUE = 42.",
            verify_cmd='python3 -c "from demo import VALUE; assert VALUE == 42"',
            invariants=["demo.py"],
        )

        def coder_fn(spec_text: str, model: str) -> dict[str, Any]:
            coders_tried.append(model)
            value = 1 if len(coders_tried) == 1 else 42
            (base / "demo.py").write_text(f"VALUE = {value}\n", encoding="utf-8")
            return {"ok": True, "model": model}

        def verify_fn(cmd: str, timeout: int) -> tuple[int, str]:
            text = (base / "demo.py").read_text(encoding="utf-8") if (base / "demo.py").exists() else ""
            if "VALUE = 42" in text:
                return 0, "ok: VALUE = 42"
            return 1, 'AssertionError: VALUE != 42\n  File "demo.py", line 1, in <module>\nAssertionError'

        result = execute_plan_build_loop(
            plan, cwd=td, max_rounds=2, coder_fn=coder_fn, verify_fn=verify_fn,
        )

    ok = bool(
        result.get("ok")
        and result.get("status") == "DONE"
        and result.get("rounds") == 2
        and coders_tried == list(DEFAULT_CODERS)
        and result.get("file_hashes")
    )
    payload = {
        "ok": ok,
        "status": result.get("status"),
        "rounds": result.get("rounds"),
        "coder_used": result.get("coder_used"),
        "coders_tried": coders_tried,
        "verify_rc": result.get("verify_rc"),
        "file_hashes": result.get("file_hashes", {}),
        "history": result.get("history", []),
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    return 0 if ok else 1


def _load_plan_json(path: str) -> tuple[BuildPlan, str | None]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("plan"), dict):
        data = data["plan"]
    if not isinstance(data, dict):
        raise TypeError("plan JSON must be an object")
    cwd = data.pop("cwd", None)
    return BuildPlan.from_dict(data), (str(cwd) if cwd else None)


def main(argv: list[str] | None = None) -> int:
    """CLI: ``build selftest`` | ``build --goal/--spec/--verify`` | ``build --plan-json``."""
    parser = argparse.ArgumentParser(prog="omega build", description="Mechanical plan -> coder pool -> verify -> rebuild loop")
    parser.add_argument("command", nargs="?", default=None, help="'selftest' for the in-memory 2-round self-test")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--goal", default="")
    parser.add_argument("--spec", default="")
    parser.add_argument("--verify", dest="verify", default="")
    parser.add_argument("--files", default="", help="comma-separated target files")
    parser.add_argument("--invariants", default="", help="comma-separated invariant substrings")
    parser.add_argument("--max-rounds", type=int, default=3)
    parser.add_argument("--cwd", default=None)
    parser.add_argument("--plan-json", default=None)
    parser.add_argument("--timeout-s", type=int, default=180)
    parser.add_argument("--verify-timeout-s", type=int, default=90)
    parser.add_argument(
        "--critic", action="store_true",
        help="after verify passes, run hostile clean-slate DeepSeek-1214 red-team gate",
    )
    parser.add_argument("--critic-timeout-s", type=int, default=120)
    args = parser.parse_args(argv)

    if args.command == "selftest" or args.selftest:
        return _run_selftest()

    try:
        if args.plan_json:
            plan, json_cwd = _load_plan_json(args.plan_json)
            cwd = args.cwd or json_cwd
        elif args.goal or args.spec or args.verify:
            plan = BuildPlan(
                goal=args.goal,
                target_files=[f.strip() for f in args.files.split(",") if f.strip()],
                spec=args.spec,
                verify_cmd=args.verify,
                invariants=[i.strip() for i in args.invariants.split(",") if i.strip()],
            )
            cwd = args.cwd
        else:
            print(json.dumps(
                {"ok": False, "status": "USAGE_ERROR",
                 "error": "pass 'selftest', --plan-json PATH, or --goal/--spec/--verify"},
                indent=2,
            ))
            return 2
    except (OSError, TypeError, ValueError) as exc:
        print(json.dumps({"ok": False, "status": "USAGE_ERROR", "error": f"{type(exc).__name__}: {exc}"}, indent=2))
        return 2

    result = execute_plan_build_loop(
        plan, cwd=cwd, max_rounds=args.max_rounds,
        timeout_s=args.timeout_s, verify_timeout_s=args.verify_timeout_s,
        critic=bool(args.critic), critic_timeout_s=int(args.critic_timeout_s),
    )
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
